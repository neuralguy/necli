use super::contracts::{
    api_session, FrontendAgentRun, InvalidateModelCallback, ModeChangedCallback,
    ModelChangedCallback,
};
use crate::{
    application::{
        agent::{
            lifecycle_operations::stop_background_subagent_tasks, working::finish_working_round,
        },
        history_mapper::restore_api_session_history,
        sessions::service::SharedSession,
    },
    core::{
        models::{agent::ModelSelection, agent_events::RoundProgressEvent},
        ports::model::ModelConversation,
    },
};
use std::{
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use tokio::sync::Mutex;

pub struct FrontendRuntimeService {
    _agent_run: Arc<dyn FrontendAgentRun>,
    _model_change_lock: Mutex<()>,
    _replacing_conversation: AtomicBool,
    _on_model_changed: Option<ModelChangedCallback>,
    _on_mode_changed: Option<ModeChangedCallback>,
    _invalidate_model_callback: Option<InvalidateModelCallback>,
}
impl FrontendRuntimeService {
    pub fn new(
        agent_run: Arc<dyn FrontendAgentRun>,
        on_model_changed: Option<ModelChangedCallback>,
        on_mode_changed: Option<ModeChangedCallback>,
        invalidate_model_callback: Option<InvalidateModelCallback>,
    ) -> Self {
        Self {
            _agent_run: agent_run,
            _model_change_lock: Mutex::new(()),
            _replacing_conversation: AtomicBool::new(false),
            _on_model_changed: on_model_changed,
            _on_mode_changed: on_mode_changed,
            _invalidate_model_callback: invalidate_model_callback,
        }
    }
    pub fn agent_run(&self) -> Arc<dyn FrontendAgentRun> {
        self._agent_run.clone()
    }
    pub fn session(&self) -> Option<SharedSession> {
        self._agent_run.session()
    }
    pub fn model_label(&self) -> String {
        let model = self._agent_run.model();
        if model.display_name.is_empty() {
            model.model_id
        } else {
            model.display_name
        }
    }
    pub fn working_directory(&self) -> PathBuf {
        self._agent_run.working_directory()
    }
    pub fn mode(&self) -> &'static str {
        self._agent_run.mode().value()
    }
    pub fn turn_active(&self) -> bool {
        self._agent_run.turn_lock().try_lock().is_err()
    }
    pub async fn activate_model(
        &self,
        provider_id: &str,
        model_id: &str,
        display_name: &str,
    ) -> Result<Arc<dyn ModelConversation>, String> {
        let run = &self._agent_run;
        let selection = ModelSelection {
            provider_id: provider_id.into(),
            model_id: model_id.into(),
            display_name: display_name.into(),
        };
        let _lock = self._model_change_lock.lock().await;
        let conversation;
        if self.turn_active() && !self._replacing_conversation.load(Ordering::Acquire) {
            conversation = run.conversation();
            let ctx = run.context();
            let session = ctx
                .lock()
                .api_session
                .clone()
                .ok_or("Missing API session")?;
            let changed = {
                let s = session.lock();
                (s.provider_id(), s.model_id()) != (provider_id, model_id)
            };
            if changed {
                let gateway = session.lock().gateway.clone();
                gateway.open(selection.clone())?;
                session.lock().selection = selection.clone();
                let restart = {
                    let ctx = ctx.lock();
                    ctx.routing_state.lock().clear();
                    ctx.restart_model_request.clone()
                };
                if let Some(restart) = restart {
                    restart()
                }
            }
            run.set_model(selection);
            let sink = ctx.lock().event_handler.clone();
            sink.emit(
                &RoundProgressEvent {
                    kind: "model".into(),
                    model: self.model_label(),
                    provider_id: provider_id.into(),
                    ..Default::default()
                }
                .into(),
            );
        } else {
            let _turn = run.turn_lock().lock_owned().await;
            let previous = run.conversation();
            conversation = run.runtime().model_gateway().open(selection)?;
            if let Some(session) = run.session() {
                restore_api_session_history(
                    &session.lock(),
                    &mut api_session(conversation.as_ref())?.lock(),
                )?;
            }
            previous.close().await;
            run.replace_conversation(conversation.clone())?;
        }
        if let Some(callback) = &self._on_model_changed {
            callback(&self.model_label())
        }
        Ok(conversation)
    }
    pub async fn refresh_active_model(&self) -> Result<Arc<dyn ModelConversation>, String> {
        let run = &self._agent_run;
        let _lock = run.turn_lock().lock_owned().await;
        let previous = run.conversation();
        let selection = run.model();
        let old_api = api_session(previous.as_ref())?;
        self.invalidate_model();
        self._replacing_conversation.store(true, Ordering::Release);
        struct Reset<'a>(&'a AtomicBool);
        impl Drop for Reset<'_> {
            fn drop(&mut self) {
                self.0.store(false, Ordering::Release)
            }
        }
        let _reset = Reset(&self._replacing_conversation);
        previous.close().await;
        let conversation = run.runtime().model_gateway().open(selection.clone())?;
        let new_api = api_session(conversation.as_ref())?;
        if !Arc::ptr_eq(&old_api, &new_api) {
            let mut next = new_api.lock();
            let old = old_api.lock();
            next.messages = old.messages.clone();
            next.request_count = old.request_count;
            next.image_description_cache = old.image_description_cache.clone();
        }
        run.replace_conversation(conversation.clone())?;
        run.set_model(selection);
        Ok(conversation)
    }
    pub fn invalidate_model(&self) {
        if let Some(callback) = &self._invalidate_model_callback {
            callback()
        }
    }
    pub fn set_mode(&self, mode: &str) -> Result<(), String> {
        self._agent_run.set_mode(mode.parse()?);
        self._agent_run.context().lock().mode = mode.into();
        if let Some(callback) = &self._on_mode_changed {
            callback(mode)
        }
        Ok(())
    }
    pub fn soft_stop(&self) -> bool {
        let ctx = self._agent_run.context();
        let mut ctx = ctx.lock();
        if ctx.interrupted {
            return false;
        }
        ctx.interrupted = true;
        true
    }
    pub fn hard_stop(&self) {
        let scope = {
            let ctx = self._agent_run.context();
            let mut ctx = ctx.lock();
            ctx.interrupted = true;
            ctx.hard_interrupted = true;
            ctx.interrupt_level = 2;
            ctx.tool_cancel_scope.clone()
        };
        if let Some(scope) = scope {
            scope.cancel()
        }
    }
    pub async fn stop_background_wait(&self) {
        let ctx = self._agent_run.context();
        stop_background_subagent_tasks(&ctx).await;
        finish_working_round(Some(&ctx), true, Some("stopped"));
    }
}
