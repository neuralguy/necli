use super::contracts::{api_session, FrontendAgentRun, InvalidateModelCallback};
use crate::{
    application::{
        agent::context::CompressionStats,
        history_mapper::build_api_session_history,
        sessions::{
            compression::CompressionService,
            service::{SessionService, SharedSession},
            session::Session,
        },
    },
    core::models::{
        agent_events::{HistoryArchived, PlanUpdated},
        primitives::JsonMap,
        provider_messages::BaseMessage,
    },
};
use parking_lot::Mutex;
use std::{path::PathBuf, sync::Arc};

pub type CompressionFactory =
    Arc<dyn for<'a> Fn(&'a mut Session) -> CompressionService<'a> + Send + Sync>;
#[derive(Clone)]
pub struct FrontendSessionService {
    pub session_service: SessionService,
    pub compression_service: CompressionFactory,
    pub invalidate_model_callback: Option<InvalidateModelCallback>,
}
impl FrontendSessionService {
    pub fn new(
        session_service: SessionService,
        invalidate_model_callback: Option<InvalidateModelCallback>,
    ) -> Self {
        Self {
            session_service,
            compression_service: Arc::new(|s| CompressionService::new(s)),
            invalidate_model_callback,
        }
    }
    pub fn create(&self, working_dir: &str) -> Result<Session, String> {
        self.session_service.create(working_dir)
    }
    pub fn load(&self, session_id: &str) -> Result<Option<Session>, String> {
        self.session_service.load(session_id)
    }
    pub fn history_size(&self, session_id: &str) -> Result<i64, String> {
        self.session_service.history_size(session_id)
    }
    pub fn save(&self, session: &mut Session) -> Result<(), String> {
        self.session_service.save(session)
    }
    pub fn rename(&self, session: &mut Session, user_text: &str) -> Result<(), String> {
        self.session_service.rename(session, user_text)
    }
    pub fn delete(&self, session_id: &str) -> Result<(), String> {
        self.session_service.delete(session_id)
    }
    pub fn location(&self, session: &Session, create: bool) -> Result<PathBuf, String> {
        self.session_service.location(session, create)
    }
    pub fn list_sessions(&self, limit: i64, fast: bool) -> Result<Vec<JsonMap>, String> {
        self.session_service.list_sessions(limit, fast)
    }
    pub fn get_statistics(&self, days: Option<i64>) -> Result<JsonMap, String> {
        self.session_service.get_statistics(days)
    }
    pub async fn new_chat(
        &self,
        agent_run: &dyn FrontendAgentRun,
        working_dir: &str,
    ) -> Result<SharedSession, String> {
        let mut session = self.create(working_dir)?;
        self.save(&mut session)?;
        let session = Arc::new(Mutex::new(session));
        self.activate(agent_run, session.clone()).await?;
        Ok(session)
    }
    pub async fn switch_session(
        &self,
        agent_run: &dyn FrontendAgentRun,
        session_id: &str,
    ) -> Result<SharedSession, String> {
        let session = Arc::new(Mutex::new(
            self.load(session_id)?
                .ok_or_else(|| format!("Session not found: {session_id}"))?,
        ));
        self.activate(agent_run, session.clone()).await?;
        Ok(session)
    }
    pub async fn branch(
        &self,
        agent_run: &dyn FrontendAgentRun,
        session: &Session,
    ) -> Result<SharedSession, String> {
        let branch = self.prepare_branch(session)?;
        self.activate(agent_run, branch.clone()).await?;
        Ok(branch)
    }
    pub fn prepare_branch(&self, session: &Session) -> Result<SharedSession, String> {
        let mut branch = self.create(&session.working_dir)?;
        branch.copy_history_from(session)?;
        let first = session
            .messages
            .iter()
            .find(|m| m.role == "user")
            .map(|m| m.content())
            .transpose()?
            .unwrap_or_default();
        if !first.is_empty() {
            self.rename(&mut branch, &first)?
        }
        self.save(&mut branch)?;
        Ok(Arc::new(Mutex::new(branch)))
    }
    pub async fn compress_active_history(
        &self,
        run: Arc<dyn FrontendAgentRun>,
        text: &str,
    ) -> Result<(SharedSession, CompressionStats), String> {
        let session = run.session().ok_or("No active session")?;
        let (model, pending) = {
            let api = api_session(run.conversation().as_ref())?;
            let api = api.lock();
            let pending = api
                .messages
                .last()
                .filter(|message| !message.tool_calls.is_empty())
                .cloned()
                .into_iter()
                .collect();
            (api.selection.model_id.clone(), pending)
        };
        let before = session.lock().context_tokens()?;
        let saved = self
            .compress(run, session, text, &model, None, pending)
            .await?;
        let after = saved.lock().context_tokens()?;
        Ok((saved, CompressionStats { before, after }))
    }
    pub async fn compress(
        &self,
        agent_run: Arc<dyn FrontendAgentRun>,
        session: SharedSession,
        compressed_text: &str,
        model: &str,
        tail_index: Option<i64>,
        pending_messages: Vec<BaseMessage>,
    ) -> Result<SharedSession, String> {
        let ctx = agent_run.context();
        let mut plan = ctx.lock().plan();
        if plan.is_none() {
            if let Some(service) = ctx.lock().plan_service.clone() {
                plan = service.lock().load()?
            }
        }
        let plan = plan.filter(|p| !p.is_complete());
        let mut compressed = compressed_text.to_owned();
        if let Some(plan) = &plan {
            compressed.push_str(&format!("\n\n[Active plan]\nGoal: {}", plan.goal));
            for (i, step) in plan.steps.iter().enumerate() {
                compressed.push_str(&format!(
                    "\n{}. [{}] {}",
                    i + 1,
                    step.status.value(),
                    step.title
                ))
            }
        }
        let read_images = api_session(agent_run.conversation().as_ref())?
            .lock()
            .read_images
            .clone();
        let prepared = Arc::new(Mutex::new(Vec::new()));
        let prepared_copy = prepared.clone();
        let (factory, model) = (self.compression_service.clone(), model.to_owned());
        let record_compression = move |detached: &mut Session| -> Result<(), String> {
            let mut compression = factory(detached);
            if let Some(tail) = tail_index {
                compression.compress_reset_partial(&compressed, tail, &model)?;
            } else {
                compression.compress_reset(&compressed, &model)?;
            }
            let (mut messages, _) = build_api_session_history(detached, read_images.as_ref())?;
            messages.extend(pending_messages);
            *prepared_copy.lock() = messages;
            Ok(())
        };
        let (invalidate, service, current) = (
            self.invalidate_model_callback.clone(),
            self.session_service.clone(),
            session.clone(),
        );
        // Tokio detaches a JoinHandle dropped by a cancelled caller, shielding the commit.
        let commit = tokio::spawn(async move {
            if let Some(invalidate) = invalidate {
                invalidate()
            }
            service
                .save_compression(current, record_compression)
                .await?;
            api_session(agent_run.conversation().as_ref())?
                .lock()
                .messages = std::mem::take(&mut *prepared.lock());
            let sink = agent_run.context().lock().event_handler.clone();
            sink.emit(&HistoryArchived {}.into());
            if let Some(plan) = plan {
                sink.emit(
                    &PlanUpdated {
                        plan,
                        ..Default::default()
                    }
                    .into(),
                )
            }
            Ok::<(), String>(())
        });
        commit.await.map_err(|e| e.to_string())??;
        Ok(session)
    }
    pub fn recap(&self, session: &mut Session) -> Result<String, String> {
        (self.compression_service)(session).build_compress_text(None)
    }
    pub async fn activate(
        &self,
        agent_run: &dyn FrontendAgentRun,
        session: SharedSession,
    ) -> Result<(), String> {
        let conversation = agent_run.conversation();
        let api = api_session(conversation.as_ref())?;
        let read_images = api.lock().read_images.clone();
        let (messages, _) = build_api_session_history(&session.lock(), read_images.as_ref())?;
        agent_run.replace_session(session)?;
        conversation.reset();
        api.lock().messages = messages;
        Ok(())
    }
}
