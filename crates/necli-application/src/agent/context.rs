use super::{
    project_stats::StepTracker, subagents::activity::SubagentActivity, telemetry::TurnStats,
    turn::SharedRoutingState,
};
use crate::{
    application::{
        conversation::SharedApiSession,
        planning::service::PlanService,
        prompts::{assembler::PromptContextAssembler, builder::PromptBuilder},
        skills::service::SkillService,
    },
    core::{
        models::{archive::ArchiveReference, planning::Plan},
        ports::{
            background::BackgroundManager,
            cancellation::CancellationSource,
            diagnostics::DiagnosticSink,
            events::{EventSink, NullEventSink},
            model::ModelConversation,
            permission::PermissionPolicy,
            result_cache::ResultCachePort,
            session_notes::SessionNotesRepository,
            tokens::TokenCounter,
            tools::{ToolCatalog, ToolExecutor},
            workspace::FileStateReader,
        },
    },
};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use parking_lot::Mutex;
use std::{cell::RefCell, future::Future, sync::Arc};
use tokio::task::{Id, JoinHandle};

pub type SharedContext = Arc<Mutex<AgentContext>>;
pub struct CompressionStats {
    pub before: i64,
    pub after: i64,
}
pub type HistoryCompressor = Arc<
    dyn Fn(String) -> BoxFuture<'static, Result<Option<CompressionStats>, String>> + Send + Sync,
>;
pub type SaveSubagentRun =
    Arc<dyn Fn(String) -> BoxFuture<'static, Result<Vec<ArchiveReference>, String>> + Send + Sync>;

/// Mutable state belonging to one conversation.
pub struct AgentContext {
    pub history_compressor: Option<HistoryCompressor>,
    pub plan_service: Option<Arc<Mutex<PlanService>>>,
    pub working_dir: String,
    pub plan_dir: String,
    pub event_handler: Arc<dyn EventSink>,
    pub permission_policy: Option<Arc<dyn PermissionPolicy>>,
    pub subagent_max_concurrency: i64,
    pub interrupted: bool,
    pub hard_interrupted: bool,
    pub interrupt_level: i64,
    pub mode: String,
    pub session_id: String,
    pub step_tracker: StepTracker,
    pub silent_console: bool,
    pub tool_cancel_scope: Option<Arc<dyn CancellationSource>>,
    pub api_session: Option<SharedApiSession>,
    pub conversation: Option<Arc<dyn ModelConversation>>,
    pub restart_model_request: Option<Arc<dyn Fn() + Send + Sync>>,
    pub result_cache: Option<Arc<dyn ResultCachePort>>,
    pub tool_catalog: Option<Arc<dyn ToolCatalog>>,
    pub tool_executor: Option<Arc<dyn ToolExecutor>>,
    pub diagnostics: Option<Arc<dyn DiagnosticSink>>,
    pub token_counter: Option<Arc<dyn TokenCounter>>,
    pub session_notes: Option<Arc<dyn SessionNotesRepository>>,
    pub file_state: Option<Arc<dyn FileStateReader>>,
    pub prompt_assembler: Option<Arc<PromptContextAssembler>>,
    pub prompt_builder: Option<Arc<PromptBuilder>>,
    pub subagent_activity: Arc<SubagentActivity>,
    pub save_subagent_run: Option<SaveSubagentRun>,
    pub background_tasks: IndexMap<Id, (String, JoinHandle<()>)>,
    /// Already-started archive writes finish even when the requesting run is aborted.
    pub background_checkpoints: IndexMap<Id, JoinHandle<()>>,
    pub background_manager: Option<Arc<dyn BackgroundManager>>,
    pub waiting_for_background: bool,
    pub routing_state: SharedRoutingState,
    pub skills: Option<Arc<SkillService>>,
    pub _turn_stats: Option<Arc<Mutex<TurnStats>>>,
}
impl Default for AgentContext {
    fn default() -> Self {
        Self {
            history_compressor: None,
            plan_service: None,
            working_dir: std::env::current_dir()
                .unwrap_or_default()
                .to_string_lossy()
                .into_owned(),
            plan_dir: String::new(),
            event_handler: Arc::new(NullEventSink),
            permission_policy: None,
            subagent_max_concurrency: super::subagent_api::MAX_SUBAGENT_CONCURRENCY,
            interrupted: false,
            hard_interrupted: false,
            interrupt_level: 0,
            mode: "agent".into(),
            session_id: String::new(),
            step_tracker: StepTracker::default(),
            silent_console: false,
            tool_cancel_scope: None,
            api_session: None,
            conversation: None,
            restart_model_request: None,
            result_cache: None,
            tool_catalog: None,
            tool_executor: None,
            diagnostics: None,
            token_counter: None,
            session_notes: None,
            file_state: None,
            prompt_assembler: None,
            prompt_builder: None,
            subagent_activity: Arc::new(SubagentActivity::new()),
            save_subagent_run: None,
            background_tasks: IndexMap::new(),
            background_checkpoints: IndexMap::new(),
            background_manager: None,
            waiting_for_background: false,
            routing_state: SharedRoutingState::default(),
            skills: None,
            _turn_stats: None,
        }
    }
}
impl AgentContext {
    pub fn plan(&self) -> Option<Plan> {
        self.plan_service
            .as_ref()
            .and_then(|p| p.lock().plan.clone())
    }
    pub fn set_plan(&self, value: Option<Plan>) -> Result<(), String> {
        self.plan_service
            .as_ref()
            .ok_or("Plan service has not been composed")?
            .lock()
            .plan = value;
        Ok(())
    }
    pub fn effective_plan_dir(&self) -> &str {
        if self.plan_dir.is_empty() {
            &self.working_dir
        } else {
            &self.plan_dir
        }
    }
    pub fn has_running_subagents(&self) -> bool {
        self.background_tasks
            .values()
            .any(|(name, task)| !task.is_finished() && name.starts_with("subagent-run-"))
    }
    pub fn reset_interrupt(&mut self) {
        self.interrupted = false;
        self.hard_interrupted = false;
        self.interrupt_level = 0;
    }
}
thread_local! {static CURRENT:RefCell<Option<SharedContext>>=const{RefCell::new(None)};}
pub fn get_current_context() -> Option<SharedContext> {
    CURRENT.with_borrow(Clone::clone)
}
pub fn set_current_context(context: Option<SharedContext>) -> Option<SharedContext> {
    CURRENT.with(|c| c.replace(context))
}
pub fn use_agent_context<T>(context: SharedContext, operation: impl FnOnce() -> T) -> T {
    super::super::scoped(&CURRENT, Some(context), operation)
}
pub async fn use_agent_context_async<F: Future>(context: SharedContext, operation: F) -> F::Output {
    super::super::scoped_future(&CURRENT, Some(context), operation).await
}

/// Keep task ownership in the run and discard finished handles even on cancellation.
pub fn spawn_background(
    context: &SharedContext,
    name: String,
    operation: impl Future<Output = ()> + Send + 'static,
) -> Option<Id> {
    spawn_owned(context, Some(name), operation)
}

/// Track a shielded save separately so shutdown waits for it rather than
/// cancelling it with the command that requested the save.
pub fn spawn_checkpoint(
    context: &SharedContext,
    operation: impl Future<Output = ()> + Send + 'static,
) -> Option<Id> {
    spawn_owned(context, None, operation)
}

fn spawn_owned(
    context: &SharedContext,
    name: Option<String>,
    operation: impl Future<Output = ()> + Send + 'static,
) -> Option<Id> {
    struct Cleanup {
        owner: std::sync::Weak<Mutex<AgentContext>>,
        id: Arc<std::sync::OnceLock<Id>>,
        checkpoint: bool,
    }
    impl Drop for Cleanup {
        fn drop(&mut self) {
            if let (Some(ctx), Some(id)) = (self.owner.upgrade(), self.id.get()) {
                let notify = {
                    let mut ctx = ctx.lock();
                    if self.checkpoint {
                        ctx.background_checkpoints.shift_remove(id);
                        None
                    } else {
                        let removed = ctx.background_tasks.shift_remove(id);
                        let worker =
                            removed.is_some_and(|(name, _)| name.starts_with("subagent-run-"));
                        if worker && !ctx.has_running_subagents() {
                            ctx.background_manager.clone()
                        } else {
                            None
                        }
                    }
                };
                // A worker may have already published its result while its
                // handle was still visible. The pump can consume that signal
                // early and reject continuation. Re-arm the owner's event only
                // when its last active worker is gone, without publishing a
                // second result or waking an already detached session.
                if let Some(event) = notify.and_then(|background| background.get_finish_event()) {
                    event.set();
                }
            }
        }
    }
    let runtime = tokio::runtime::Handle::try_current().ok()?;
    let id = Arc::new(std::sync::OnceLock::new());
    // A pre-poll abort still drops this guard, like an asyncio done callback.
    let cleanup = Cleanup {
        owner: Arc::downgrade(context),
        id: id.clone(),
        checkpoint: name.is_none(),
    };
    let (registered, ready) = tokio::sync::oneshot::channel();
    let task = runtime.spawn(async move {
        let _cleanup = cleanup;
        if ready.await.is_ok() {
            operation.await;
        }
    });
    let key = task.id();
    let mut ctx = context.lock();
    let _ = id.set(key);
    match name {
        Some(name) => {
            ctx.background_tasks.insert(key, (name, task));
        }
        None => {
            ctx.background_checkpoints.insert(key, task);
        }
    }
    drop(ctx);
    if registered.send(()).is_err() {
        let mut ctx = context.lock();
        ctx.background_tasks.shift_remove(&key);
        ctx.background_checkpoints.shift_remove(&key);
        return None;
    }
    Some(key)
}
