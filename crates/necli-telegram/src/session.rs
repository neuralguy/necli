//! Own the submission queue and one persistent, interruptible messenger run.
use super::{
    bridge::{IncomingAttachment, IncomingQueue, TelegramBridge},
    poll::TelegramPollInteraction,
    presenter::TelegramEventHandler,
    view_helpers::escape_html,
};
use crate::{
    application::{
        agent::{
            context::use_agent_context_async,
            lifecycle_operations::{partition_background_results, stop_background_subagent_tasks},
            requests::AgentRunRequest,
            runner::AgentRun,
            working::finish_working_round,
        },
        attachment_context::{append_attachment_context, sync_image_descriptions},
        frontend::{
            contracts::{api_session, FrontendAgentRun},
            maintenance::FrontendMaintenanceService,
        },
        sessions::service::SharedSession,
    },
    core::{
        model_mapper::truthy,
        models::agent::UserRequest,
        ports::{background::BackgroundManager, permission::PermissionPolicy},
    },
    interfaces::shared::agent_queue::{AgentQueue, QueueHooks},
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Weak,
};
use tokio::sync::oneshot;
type Result<T = ()> = std::result::Result<T, String>;

pub struct TelegramSession {
    pub run: Arc<AgentRun>,
    pub maintenance: FrontendMaintenanceService,
    pub bridge: TelegramBridge,
    pub presenter: Arc<TelegramEventHandler>,
    pub background: Arc<dyn BackgroundManager>,
    pub queue: AgentQueue,
    active_turn: Mutex<Option<oneshot::Sender<()>>>,
    resume_queued: AtomicBool,
    turn_finished: tokio::sync::Notify,
    serving: AtomicBool,
}
impl TelegramSession {
    pub fn new(
        run: Arc<AgentRun>,
        maintenance: FrontendMaintenanceService,
        bridge: TelegramBridge,
        presenter: Arc<TelegramEventHandler>,
        poll: Arc<TelegramPollInteraction>,
        permission_policy: Arc<dyn PermissionPolicy>,
    ) -> Arc<Self> {
        let background = run.runtime.background.clone();
        let session = Arc::new_cyclic(|this: &Weak<Self>| {
            let turn = this.clone();
            let slash = this.clone();
            let waiting = this.clone();
            let start = bridge.downgrade();
            let errors = bridge.downgrade();
            let queue = AgentQueue::new(
                bridge.services.settings.clone(),
                bridge.services.diagnostics.clone(),
                Arc::new(move |texts, attachments| {
                    let weak = turn.clone();
                    Box::pin(async move {
                        let session = weak.upgrade().ok_or("Telegram session closed")?;
                        let message = session._run_message(texts, attachments);
                        if let Some(topics) = session.bridge.topics() {
                            let thread =
                                session.bridge.state.lock().next_thread.unwrap_or_default();
                            topics.scope(thread, message).await
                        } else {
                            message.await
                        }
                    })
                }),
                Arc::new(move |action| {
                    let weak = slash.clone();
                    Box::pin(async move {
                        let session = weak.upgrade().ok_or("Telegram session closed")?;
                        super::topics::inherit(session._run_action(&action)).await
                    })
                }),
                Arc::new(move || waiting.upgrade().is_some_and(|s| s._is_waiting())),
                QueueHooks {
                    on_telegram_start: Some(Arc::new(move |id| {
                        let weak = start.clone();
                        Box::pin(async move {
                            if let Some(bridge) = weak.upgrade() {
                                bridge.begin_queued_message(id).await
                            }
                            Ok(())
                        })
                    })),
                    on_error: Some(Arc::new(move |error| {
                        if let Some(bridge) = errors.upgrade() {
                            bridge.report_queue_failure(error)
                        }
                        Ok(())
                    })),
                    ..Default::default()
                },
            );
            Self {
                run: run.clone(),
                maintenance,
                bridge: bridge.clone(),
                presenter,
                background,
                queue,
                active_turn: Default::default(),
                resume_queued: Default::default(),
                turn_finished: Default::default(),
                serving: Default::default(),
            }
        });
        {
            let mut hooks = bridge.hooks.lock();
            let weak = Arc::downgrade(&session);
            hooks.topic_busy = Some(Arc::new(move || {
                weak.upgrade().is_none_or(|s| s._topic_busy())
            }));
            let weak = Arc::downgrade(&session);
            hooks.is_message_pending = Some(Arc::new(move |id| {
                weak.upgrade()
                    .is_some_and(|s| s.queue.is_telegram_pending(id))
            }));
            let weak = Arc::downgrade(&session);
            hooks.cancel_pending_message = Some(Arc::new(move |id| {
                weak.upgrade().is_some_and(|s| s.queue.cancel_telegram(id))
            }));
            let weak = Arc::downgrade(&session);
            hooks.cancel_active_turn = Some(Arc::new(move || {
                if let Some(s) = weak.upgrade() {
                    s._cancel_active_turn()
                }
            }));
        }
        *run.interaction_port.write() = Some(poll);
        let weak = Arc::downgrade(&session);
        {
            let mut ctx = run.context.lock();
            ctx.permission_policy = Some(permission_policy);
            ctx.history_compressor = Some(Arc::new(move |text| {
                let weak = weak.clone();
                Box::pin(async move {
                    let session = weak.upgrade().ok_or("Telegram session closed")?;
                    session._compress_in_flight(&text).await.map(Some)
                })
            }))
        }
        session
    }
    fn session(&self) -> Result<SharedSession> {
        self.run.session().ok_or_else(|| "No active session".into())
    }
    pub fn _topic_busy(&self) -> bool {
        self.queue.busy()
            || self.queue.has_pending()
            || self.bridge.agent_busy()
            || self.background.running()
    }
    fn _is_waiting(&self) -> bool {
        self.run.context.lock().waiting_for_background
    }
    pub fn _cancel_active_turn(&self) {
        if let Some(tx) = self.active_turn.lock().take() {
            let _ = tx.send(());
        }
    }
    async fn _detach_previous_session(&self) -> Result {
        stop_background_subagent_tasks(&self.run.context).await;
        self.background.discard_delivery();
        finish_working_round(Some(&self.run.context), true, Some("stopped"));
        self.bridge.end_turn(false).await;
        let skills = self.run.context.lock().skills.clone();
        if let Some(skills) = skills {
            skills.reset()
        }
        if let Some(permissions) = &self.bridge.services.permissions {
            permissions.reset_session()?
        }
        Ok(())
    }
    fn _schedule_background_resume(&self) {
        {
            let ctx = self.run.context.lock();
            if !ctx.waiting_for_background || ctx.hard_interrupted || ctx.has_running_subagents() {
                return;
            }
        }
        if self.background.has_pending_finished() {
            if !truthy(
                &self
                    .bridge
                    .services
                    .settings
                    .get("background_autoresume", true.into()),
            ) {
                return;
            }
        } else if self.background.running() {
            return;
        }
        if !self.resume_queued.swap(true, Ordering::AcqRel) {
            self.queue.submit_slash("background_resume", true, false)
        }
    }
    async fn _watch_background(&self) -> Result {
        let event = self
            .background
            .get_finish_event()
            .ok_or("Background finish event unavailable")?;
        loop {
            event.wait().await;
            self.background.clear_finish_event(true);
            self._schedule_background_resume()
        }
    }
    pub async fn _read_messages(&self, incoming: Arc<IncomingQueue>) -> Result {
        while let Some(message) = incoming.get().await {
            if let Some(action) = message
                .text
                .strip_prefix("__tg_action__:")
                .filter(|_| message.message_id.is_none())
            {
                self.queue.submit_slash(
                    action,
                    matches!(action, "stop_background" | "new_chat"),
                    false,
                );
                continue;
            }
            self.queue.submit_telegram(
                message.text,
                message.message_id,
                message.attachments,
                self.bridge.in_active_topic(message.message_id)?,
            );
            if let Some(id) = message.message_id {
                self.bridge.schedule_queue_notice(id).await
            }
        }
        Ok(())
    }
    async fn _run_agent(
        &self,
        mut request: AgentRunRequest,
        message_id: Option<&str>,
        preview: &str,
    ) -> Result {
        if let Some(id) = message_id {
            self.bridge
                .begin_user_task(preview, self.session()?, id, self.run.model())
                .await?
        }
        request.file_delivery = Some(Arc::new(self.bridge.clone()));
        self.run.execute(request).await.map_err(|e| e.to_string())?;
        Ok(())
    }
    fn save(&self) -> Result {
        let session = self.session()?;
        let descriptions = api_session(self.run.conversation().as_ref())?
            .lock()
            .image_description_cache
            .clone();
        let mut session = session.lock();
        let start = session.active_start_index()?;
        sync_image_descriptions(&mut session.messages[start..], &descriptions)?;
        self.bridge.services.sessions()?.save(&mut session)
    }
    async fn _execute_turn(
        &self,
        request: AgentRunRequest,
        message_id: Option<&str>,
        preview: &str,
    ) -> Result {
        self.bridge.begin_turn()?;
        let (tx, rx) = oneshot::channel();
        *self.active_turn.lock() = Some(tx);
        let result = tokio::select! {
            result=use_agent_context_async(self.run.context.clone(),self._run_agent(request,message_id,preview))=>result,
            _=rx=>{self.bridge.finish_request_notice(None,false);Ok(())},
        };
        self.active_turn.lock().take();
        let result = result.and(self.save());
        if let Err(error) = &result {
            self.bridge.record(
                "error",
                "telegram.turn_failed",
                "Telegram turn failed",
                json!({"exception":error}),
            );
            self.bridge.report_turn_failure(error)
        }
        self.bridge.stop_typing();
        self.bridge
            .end_turn(result.is_ok() && self._is_waiting())
            .await;
        if result.is_ok() {
            self._schedule_background_resume()
        }
        self.turn_finished.notify_waiters();
        Ok(())
    }
    pub async fn _run_message(
        &self,
        texts: Vec<String>,
        attachments: Vec<IncomingAttachment>,
    ) -> Result {
        let text = texts.join("\n");
        let sessions = self.bridge.services.sessions()?;
        let topics = self.bridge.topics();
        let preview = if text.is_empty() {
            attachments
                .iter()
                .map(|a| a.name.as_str())
                .collect::<Vec<_>>()
                .join(", ")
        } else {
            text.clone()
        };
        if let Some(topics) = &topics {
            let target = {
                let _lock = topics.lock.lock().await;
                topics.prepare(topics.thread(), &preview, false, false)?
            };
            let id = target.lock().id.clone();
            if id != self.session()?.lock().id {
                self._detach_previous_session().await?;
                sessions.activate(&*self.run, target).await?;
                self.presenter.projection.lock().reset_round()
            }
        }
        let session = self.session()?;
        let references = attachments
            .iter()
            .map(|a| Value::Object(a.to_history()))
            .collect::<Vec<_>>();
        let (continuation, message) = {
            let mut s = session.lock();
            let continuation = s.message_count() > 0;
            if !continuation && topics.is_none() {
                sessions.rename(&mut s, &preview)?
            }
            let message = s.add_user_message(
                &text,
                &self.bridge.services.runtime()?.model_label(),
                Some(references.clone()),
            )?;
            (continuation, message)
        };
        if let Some(topics) = topics.filter(|_| !continuation) {
            topics
                .name_first_turn(topics.thread(), &session, &preview)
                .await?
        }
        let (notice, notifications) = {
            let mut ctx = self.run.context.lock();
            if !ctx.has_running_subagents() && self.background.has_pending_finished() {
                partition_background_results(self.background.drain(), &mut ctx)?
            } else {
                Default::default()
            }
        };
        let request = AgentRunRequest {
            request: UserRequest {
                text: append_attachment_context(&text, &references)?,
                images: attachments
                    .into_iter()
                    .filter(|a| a.is_image)
                    .map(|a| a.path)
                    .collect(),
            },
            is_continuation: continuation,
            runtime_events: (!notice.is_empty()).then_some(notice).into_iter().collect(),
            background_notifications: Some(notifications),
            event_sink: Some(self.presenter.clone()),
            ..Default::default()
        };
        self._execute_turn(request, Some(&message.id), &preview)
            .await
    }
    async fn _compress_in_flight(&self, text: &str) -> Result<String> {
        let (model, pending) = {
            let conversation = api_session(self.run.conversation().as_ref())?;
            let c = conversation.lock();
            let pending = c
                .messages
                .last()
                .filter(|m| !m.tool_calls.is_empty())
                .cloned()
                .into_iter()
                .collect();
            (c.selection.model_id.clone(), pending)
        };
        let session = self
            .bridge
            .services
            .sessions()?
            .compress(
                self.run.clone(),
                self.session()?,
                text,
                &model,
                None,
                pending,
            )
            .await?;
        let summary = session
            .lock()
            .latest_compression()
            .ok_or("Missing compression record")?
            .summary
            .clone();
        Ok(summary)
    }
    async fn _resume_background(&self) -> Result {
        self.resume_queued.store(false, Ordering::Release);
        let (notice, notifications) = {
            let mut ctx = self.run.context.lock();
            if !ctx.waiting_for_background || ctx.hard_interrupted || ctx.has_running_subagents() {
                return Ok(());
            }
            partition_background_results(self.background.drain(), &mut ctx)?
        };
        if notice.is_empty() && notifications.is_empty() {
            finish_working_round(Some(&self.run.context), false, None);
            self.bridge.end_turn(self._is_waiting()).await;
            return Ok(());
        }
        self._execute_turn(
            AgentRunRequest {
                is_continuation: true,
                background_resume: true,
                user_initiated: false,
                runtime_events: (!notice.is_empty()).then_some(notice).into_iter().collect(),
                background_notifications: Some(notifications),
                event_sink: Some(self.presenter.clone()),
                ..Default::default()
            },
            None,
            "",
        )
        .await
    }
    pub async fn _run_action(&self, action: &str) -> Result {
        let (name, mut placeholder) = action.split_once(':').unwrap_or((action, ""));
        let sessions = self.bridge.services.sessions()?;
        match name {
            "background_resume" => self._resume_background().await?,
            "stop_background" => {
                self.bridge.services.runtime()?.stop_background_wait().await;
                self.bridge.end_turn(false).await
            }
            "new_chat" => {
                self._detach_previous_session().await?;
                sessions
                    .new_chat(&*self.run, &self.run.working_directory.to_string_lossy())
                    .await?;
                self.bridge.send(self.bridge.t("tgm.new_chat_done"), false)
            }
            "switch_session" => {
                let result: Result = async {
                    let session = self.session()?;
                    if session.lock().id != placeholder {
                        sessions.save(&mut session.lock())?;
                        self._detach_previous_session().await?;
                        sessions.switch_session(&*self.run, placeholder).await?;
                    }
                    Ok(())
                }
                .await;
                if let Err(error) = result {
                    self.bridge.record(
                        "warning",
                        "telegram.session.switch_failed",
                        "Не удалось переключить сессию из Telegram",
                        json!({"exception":error,"session_id":placeholder}),
                    );
                    self.bridge
                        .send(self.bridge.t("tgm.session_switch_failed"), true);
                    return Ok(());
                }
                self.presenter.projection.lock().reset_round();
                self.bridge.send_session_history(&self.session()?)?;
            }
            "compress" => {
                let session = self.session()?;
                if let Some(topics) = self.bridge.topics() {
                    let (thread, rest) =
                        placeholder.split_once(':').ok_or("Invalid topic action")?;
                    placeholder = rest;
                    let id = session.lock().id.clone();
                    if topics.find(&id)? != Some(thread.parse().map_err(|_| "Invalid topic")?) {
                        self.bridge
                            .replace_message_text(
                                placeholder.parse().map_err(|_| "Invalid placeholder")?,
                                &self.bridge.t("tgm.topic_inactive"),
                            )
                            .await;
                        return Ok(());
                    }
                }
                let source = self.maintenance.recap_source(&mut session.lock())?;
                let mut summary = self.bridge.t("tgm.compress_failed");
                let result: Result = async {
                    if !source.trim().is_empty() {
                        let (text, model) = self
                            .maintenance
                            .generate_compression(&source, "compress")
                            .await?;
                        if !text.trim().is_empty() {
                            let session = sessions
                                .compress(self.run.clone(), session, &text, &model, None, vec![])
                                .await?;
                            summary = session
                                .lock()
                                .latest_compression()
                                .ok_or("Missing compression record")?
                                .summary
                                .clone();
                        }
                    }
                    Ok(())
                }
                .await;
                if placeholder.is_empty() {
                    self.bridge.send(escape_html(summary), false)
                } else {
                    self.bridge
                        .replace_message_text(
                            placeholder.parse().map_err(|_| "Invalid placeholder")?,
                            &escape_html(summary),
                        )
                        .await
                }
                result?
            }
            _ => {}
        }
        Ok(())
    }
    pub async fn serve(&self) -> Result {
        let (connected, detail) = self.bridge.connect_pool(None).await?;
        if !connected {
            return Err(format!("Telegram could not connect: {detail}"));
        }
        self.bridge.send(self.bridge.t("tgm.agent_started"), true);
        self.serving.store(true, Ordering::Release);
        let incoming = self
            .bridge
            .incoming_queue()
            .ok_or("Telegram input queue unavailable")?;
        self.queue.start();
        let result = tokio::select! {
            result=self._read_messages(incoming)=>result,
            result=self._watch_background()=>result,
            _=self.bridge.wait_for_disconnect()=>Ok(()),
        };
        self.stop().await;
        result?;
        Err("Telegram polling stopped".into())
    }
    pub async fn stop(&self) {
        if !self.serving.swap(false, Ordering::AcqRel) {
            return;
        }
        let done = self.turn_finished.notified();
        if self.active_turn.lock().is_some() {
            if let Some(runtime) = &self.bridge.services.runtime {
                runtime.hard_stop()
            }
            self._cancel_active_turn();
            let _ = tokio::time::timeout(std::time::Duration::from_secs(5), done).await;
        }
        self.queue.stop().await;
        self.bridge.send(self.bridge.t("tgm.agent_stopped"), true)
    }
    pub fn unbind(&self) {
        *self.run.interaction_port.write() = None;
        let mut ctx = self.run.context.lock();
        ctx.permission_policy = None;
        ctx.history_compressor = None
    }
}
