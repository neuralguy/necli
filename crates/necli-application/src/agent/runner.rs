use super::{
    context::{AgentContext, SaveSubagentRun, SharedContext},
    dependencies::RunToolServicesFactory,
    engine::{AgentEngine, AgentEngineServices, Services},
    executor::execute_and_show_async,
    lifecycle_operations::{run_user_prompt_hooks, stop_background_subagent_tasks},
    loop_kernel::{LoopError, LoopResult, ModelToolLoop},
    main_lifecycle::MainLifecycle,
    main_policies::{ContinuationFactory, ModelDelivery},
    requests::AgentRunRequest,
    runtime::AgentRuntime,
    telemetry::{RunTelemetry, TurnStats},
    turn::{text_result, use_agent_turn, ActiveTurn, AgentTurn},
};
use crate::{
    application::{
        frontend::contracts::{
            api_session, FrontendAgentRun, FrontendRunRuntime, WorkingRoundCallback,
        },
        planning::service::PlanService,
        prompts::{assembler::PromptContextAssembler, builder::PromptBuilder},
        sessions::{
            event_recorder::TypedEventRecorder,
            service::{SessionService, SharedSession},
        },
        skills::service::SkillService,
    },
    core::{
        models::{
            agent::{AgentMode, ModelSelection, TurnResult, TurnState},
            agent_events::TurnCompleted,
            archive::ArchiveReference,
            events::AgentEvent,
        },
        ports::{
            events::EventSink,
            hooks::HookPort,
            interaction::{FileDeliveryPort, UserInteractionPort},
            model::{ModelConversation, ModelGateway},
            permission::PermissionPolicy,
            result_cache::ResultCachePort,
            session_notes::SessionNotesRepository,
            tokens::TokenCounter,
            workspace::FileStateReader,
        },
    },
};
use futures::future::BoxFuture;
use parking_lot::{Mutex, RwLock};
use std::{
    future::{poll_fn, Future},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, OnceLock, Weak,
    },
};
use tokio::sync::Mutex as AsyncMutex;

pub struct _RecordedRunEvents {
    pub recorder: Arc<TypedEventRecorder>,
    pub frontend: Arc<dyn EventSink>,
}
impl _RecordedRunEvents {
    pub fn try_emit(&self, event: &AgentEvent) -> Result<(), String> {
        if matches!(event,AgentEvent::BackgroundJobEvent(e) if e.kind=="updated"&&e.job.status!="running")
        {
            struct Deliver<'a>(&'a dyn EventSink, &'a AgentEvent);
            impl Drop for Deliver<'_> {
                fn drop(&mut self) {
                    self.0.emit(self.1)
                }
            }
            let _deliver = Deliver(self.frontend.as_ref(), event);
            return self.recorder.try_emit(event);
        }
        self.recorder.try_emit(event)?;
        self.frontend.emit(event);
        Ok(())
    }
}
impl EventSink for _RecordedRunEvents {
    fn emit(&self, event: &AgentEvent) {
        if let Err(e) = self.try_emit(event) {
            panic!("event recording failed: {e}")
        }
    }
}
pub struct AgentRunConfig {
    pub runtime: Arc<AgentRuntime>,
    pub model: ModelSelection,
    pub working_directory: PathBuf,
    pub mode: AgentMode,
    pub session: Option<SharedSession>,
    pub conversation: Option<Arc<dyn ModelConversation>>,
    pub event_sink: Option<Arc<dyn EventSink>>,
    pub permission_policy: Option<Arc<dyn PermissionPolicy>>,
    pub subagent_max_concurrency: i64,
    pub interaction_port: Option<Arc<dyn UserInteractionPort>>,
    pub engine: Option<Arc<AgentEngine>>,
    pub delivery: Arc<dyn ModelDelivery>,
    pub continuation: ContinuationFactory,
    pub working_round: Option<WorkingRoundCallback>,
    pub background: bool,
    pub hooks: Arc<dyn HookPort>,
    pub result_cache: Arc<dyn ResultCachePort>,
    pub token_counter: Arc<dyn TokenCounter>,
    pub session_notes: Arc<dyn SessionNotesRepository>,
    pub file_state: Arc<dyn FileStateReader>,
    pub prompt_assembler: Arc<PromptContextAssembler>,
    pub prompt_builder: Arc<PromptBuilder>,
    pub run_tools: RunToolServicesFactory,
    pub plan_service: Option<Arc<Mutex<PlanService>>>,
    pub session_service: Option<SessionService>,
    pub skills: Option<Arc<SkillService>>,
}

pub struct AgentRun {
    pub runtime: Arc<AgentRuntime>,
    pub session: RwLock<Option<SharedSession>>,
    pub session_service: Option<SessionService>,
    pub model: RwLock<ModelSelection>,
    pub working_directory: PathBuf,
    pub mode: RwLock<AgentMode>,
    pub conversation: RwLock<Arc<dyn ModelConversation>>,
    pub _recorder: Arc<TypedEventRecorder>,
    pub event_sink: RwLock<Arc<dyn EventSink>>,
    pub run_tools: RunToolServicesFactory,
    pub interaction_port: RwLock<Option<Arc<dyn UserInteractionPort>>>,
    pub engine: Arc<AgentEngine>,
    pub delivery: Arc<dyn ModelDelivery>,
    pub continuation: ContinuationFactory,
    pub working_round: Option<WorkingRoundCallback>,
    pub background: AtomicBool,
    pub hooks: Arc<dyn HookPort>,
    pub context: SharedContext,
    pub turn_lock: Arc<AsyncMutex<()>>,
    closing: OnceLock<AsyncMutex<Option<RunShutdown>>>,
}

/// Keep the in-flight join handles with the run if a waiter disappears.
/// Once the conversation starts closing, even cancellation or a panic in
/// that callback must release the cache without calling close a second time.
struct RunShutdown {
    drain: BoxFuture<'static, ()>,
    cache: Option<Arc<dyn ResultCachePort>>,
}

impl Drop for RunShutdown {
    fn drop(&mut self) {
        if let Some(cache) = &self.cache {
            cache.close();
        }
    }
}

fn save_run(service: SessionService, session: SharedSession) -> SaveSubagentRun {
    Arc::new(move |id| {
        let (service, session) = (service.clone(), session.clone());
        Box::pin(async move { service.save_subagent_run(session, &id).await })
    })
}

struct TurnEnd {
    ctx: SharedContext,
    stats: Arc<Mutex<TurnStats>>,
    previous: Option<Arc<Mutex<TurnStats>>>,
    turn: ActiveTurn,
    telemetry: RunTelemetry,
    status: Option<String>,
}
impl Drop for TurnEnd {
    fn drop(&mut self) {
        self.ctx.lock()._turn_stats = self.previous.take();
        let status = self.status.take().unwrap_or_else(|| {
            if std::thread::panicking() {
                "failed".into()
            } else {
                self.turn.state().name().to_lowercase()
            }
        });
        self.telemetry.end_turn(&self.stats.lock(), &status);
    }
}
impl AgentRun {
    pub fn new(cfg: AgentRunConfig) -> Result<Arc<Self>, String> {
        let AgentRunConfig {
            runtime,
            model,
            working_directory,
            mode,
            session,
            conversation,
            event_sink,
            permission_policy,
            subagent_max_concurrency,
            interaction_port,
            engine,
            delivery,
            continuation,
            working_round,
            background,
            hooks,
            result_cache,
            token_counter,
            session_notes,
            file_state,
            prompt_assembler,
            prompt_builder,
            run_tools,
            plan_service,
            session_service,
            skills,
        } = cfg;
        let conversation = match conversation {
            Some(c) => c,
            None => runtime.model_gateway.open(model.clone())?,
        };
        let api_session = api_session(conversation.as_ref()).ok();
        if let Some(api) = &api_session {
            api.lock().selection = model.clone()
        }
        let mut event_sink = event_sink.unwrap_or_else(|| runtime.event_sink.clone());
        let recorder = if let Some(store) = &session_service {
            let (save, append) = (store.clone(), store.clone());
            let recorder = Arc::new(TypedEventRecorder::new(
                session.clone(),
                Some(Arc::new(move |s| save.save(s))),
                Some(Arc::new(move |s, event| append.append_event(s, event))),
            ));
            if let Some(s) = &session {
                store.track(&mut s.lock())?
            }
            event_sink = Arc::new(_RecordedRunEvents {
                recorder: recorder.clone(),
                frontend: event_sink,
            });
            recorder
        } else {
            Arc::new(TypedEventRecorder::new(None, None, None))
        };
        runtime.background.bind_event_sink(event_sink.clone());
        let mut ctx = AgentContext {
            working_dir: working_directory.to_string_lossy().into_owned(),
            plan_service,
            session_id: session
                .as_ref()
                .map(|s| s.lock().id.clone())
                .unwrap_or_default(),
            mode: mode.value().into(),
            event_handler: event_sink.clone(),
            permission_policy,
            subagent_max_concurrency,
            api_session,
            conversation: Some(conversation.clone()),
            result_cache: Some(result_cache),
            token_counter: Some(token_counter),
            session_notes: Some(session_notes),
            file_state: Some(file_state),
            prompt_assembler: Some(prompt_assembler),
            prompt_builder: Some(prompt_builder),
            diagnostics: Some(runtime.diagnostics.clone()),
            tool_catalog: Some(runtime.tool_catalog.clone()),
            tool_executor: Some(runtime.tool_executor.clone()),
            background_manager: Some(runtime.background.clone()),
            skills,
            ..Default::default()
        };
        if let (Some(s), Some(store)) = (&session, &session_service) {
            ctx.subagent_activity.bind_session(s.clone());
            ctx.save_subagent_run = Some(save_run(store.clone(), s.clone()));
        }
        let context = Arc::new(Mutex::new(ctx));
        Ok(Arc::new_cyclic(move |weak: &Weak<Self>| {
            let weak = weak.clone();
            let engine = engine.unwrap_or_else(|| {
                Arc::new(AgentEngine::new(
                    Arc::new(ModelToolLoop),
                    Services::Factory(Arc::new(move |request| {
                        weak.upgrade()
                            .expect("Agent run dropped")
                            ._resolve_services(request)
                    })),
                ))
            });
            Self {
                runtime,
                session: RwLock::new(session),
                session_service,
                model: RwLock::new(model),
                working_directory,
                mode: RwLock::new(mode),
                conversation: RwLock::new(conversation),
                _recorder: recorder,
                event_sink: RwLock::new(event_sink),
                run_tools,
                interaction_port: RwLock::new(interaction_port),
                engine,
                delivery,
                continuation,
                working_round,
                background: AtomicBool::new(background),
                hooks,
                context,
                turn_lock: Arc::new(AsyncMutex::new(())),
                closing: OnceLock::new(),
            }
        }))
    }
    pub fn _resolve_services(&self, _request: &AgentRunRequest) -> Arc<dyn AgentEngineServices> {
        let model = self.model.read().clone();
        Arc::new(MainLifecycle {
            context: self.context.clone(),
            conversation: self.conversation.read().clone(),
            model: if model.display_name.is_empty() {
                model.model_id
            } else {
                model.display_name
            },
            session: self.session.read().clone(),
            session_service: self.session_service.clone(),
            delivery: self.delivery.clone(),
            continuation: self.continuation.clone(),
            working_round: self.working_round.clone(),
            prompt_hooks: Arc::new(run_user_prompt_hooks),
            execute_batch: Arc::new(execute_and_show_async),
            hooks: self.hooks.clone(),
            background: self.runtime.background.clone(),
            services: Mutex::new(None),
        })
    }
    pub async fn execute(&self, request: AgentRunRequest) -> LoopResult<TurnResult> {
        self.execute_turn(
            || self.engine.execute(&request),
            self.background.load(Ordering::Acquire),
            request.event_sink.clone(),
            request.user_initiated && !request.background_resume,
            request.file_delivery.clone(),
        )
        .await
    }
    pub async fn _execute_turn<F, Fut>(
        &self,
        operation: F,
        background: bool,
        event_sink: Option<Arc<dyn EventSink>>,
        user_initiated: bool,
        file_delivery: Option<Arc<dyn FileDeliveryPort>>,
    ) -> LoopResult<TurnResult>
    where
        F: FnOnce() -> Fut + Send,
        Fut: Future<Output = LoopResult<String>> + Send,
    {
        self.execute_turn(
            move || async move { operation().await.map(text_result) },
            background,
            event_sink,
            user_initiated,
            file_delivery,
        )
        .await
    }
    async fn execute_turn<F, Fut>(
        &self,
        operation: F,
        background: bool,
        event_sink: Option<Arc<dyn EventSink>>,
        user_initiated: bool,
        file_delivery: Option<Arc<dyn FileDeliveryPort>>,
    ) -> LoopResult<TurnResult>
    where
        F: FnOnce() -> Fut + Send,
        Fut: Future<Output = LoopResult<TurnResult>> + Send,
    {
        self.ensure_open()?;
        let _lock = self.turn_lock.lock().await;
        self.ensure_open()?;
        if let Some(mut sink) = event_sink {
            if self.session_service.is_some() {
                sink = Arc::new(_RecordedRunEvents {
                    recorder: self._recorder.clone(),
                    frontend: sink,
                })
            }
            *self.event_sink.write() = sink.clone();
            self.context.lock().event_handler = sink.clone();
            self.runtime.background.bind_event_sink(sink);
        }
        if user_initiated {
            self.context.lock().routing_state = Default::default()
        }
        let routing = self.context.lock().routing_state.clone();
        let turn =
            AgentTurn::new_result(operation, || self.context.lock().interrupted, Some(routing));
        let model = self.model.read().clone();
        let services = (self.run_tools)(
            self.context.clone(),
            model,
            self.interaction_port.read().clone(),
            background,
            file_delivery,
        );
        let id = {
            let mut ctx = self.context.lock();
            ctx.tool_catalog = Some(services.catalog);
            ctx.tool_executor = Some(services.executor);
            ctx.session_id.clone()
        };
        let stats = Arc::new(Mutex::new(self.runtime.telemetry.start_turn(&id)));
        let previous = self.context.lock()._turn_stats.replace(stats.clone());
        let mut end = TurnEnd {
            ctx: self.context.clone(),
            stats,
            previous,
            turn: (*turn).clone(),
            telemetry: self.runtime.telemetry.clone(),
            status: None,
        };
        let conversation = self.conversation.read().clone();
        // Non-Send context guards must never be dragged between executor threads.
        let mut active = std::pin::pin!(use_agent_turn(&turn, async {
            let result = turn.run_loop().await?;
            if result.state != TurnState::WAITING_BACKGROUND {
                let sink = self.event_sink.read().clone();
                sink.emit(
                    &TurnCompleted {
                        text: result.text.clone(),
                        interrupted: result.interrupted,
                    }
                    .into(),
                );
            }
            Ok::<_, LoopError>(result)
        }));
        let result = poll_fn(|cx| {
            let _scope = self.runtime.diagnostics.scope();
            let _active = conversation.activate();
            active.as_mut().poll(cx)
        })
        .await;
        end.status = Some(match &result {
            Ok(result) => result.state.name().to_lowercase(),
            Err(LoopError::Cancelled) => turn.state().name().to_lowercase(),
            Err(_) => "failed".into(),
        });
        result
    }
    pub fn replace_conversation(
        &self,
        conversation: Arc<dyn ModelConversation>,
    ) -> Result<(), String> {
        self.ensure_open()?;
        *self.conversation.write() = conversation.clone();
        *self.model.write() = conversation.selection();
        let mut ctx = self.context.lock();
        ctx.api_session = api_session(conversation.as_ref()).ok();
        ctx.conversation = Some(conversation);
        Ok(())
    }
    pub async fn save_subagent_run(&self, run_id: &str) -> Result<Vec<ArchiveReference>, String> {
        let session = self
            .session
            .read()
            .clone()
            .ok_or("Session not configured")?;
        self.session_service
            .as_ref()
            .ok_or("Session service not configured")?
            .save_subagent_run(session, run_id)
            .await
    }
    pub fn replace_session(&self, session: SharedSession) -> Result<(), String> {
        self.ensure_open()?;
        let store = self
            .session_service
            .as_ref()
            .ok_or("Session service not configured")?;
        // Tracking and directory creation can both fail. Never publish a new
        // session to the recorder, activity, or run before both have succeeded.
        let (id, location) = {
            let mut candidate = session.lock();
            let location = store.location(&candidate, true)?;
            store.track(&mut candidate)?;
            (candidate.id.clone(), location)
        };
        *self.session.write() = Some(session.clone());
        self._recorder.replace_session(session.clone());
        let activity = self.context.lock().subagent_activity.clone();
        activity.bind_session(session.clone());
        let mut ctx = self.context.lock();
        ctx.save_subagent_run = Some(save_run(store.clone(), session));
        ctx.plan_dir = location.to_string_lossy().into_owned();
        ctx.step_tracker.clear();
        if ctx.session_id != id {
            if let Some(service) = &ctx.plan_service {
                service.lock().relocate(Path::new(ctx.effective_plan_dir()))
            }
        }
        ctx.session_id = id;
        Ok(())
    }
    fn ensure_open(&self) -> Result<(), String> {
        if self.closing.get().is_some() {
            Err("agent run is closed".into())
        } else {
            Ok(())
        }
    }
    pub async fn close(&self) -> Result<(), String> {
        let closing = self.closing.get_or_init(|| {
            let context = self.context.clone();
            let cache = context.lock().result_cache.clone();
            AsyncMutex::new(Some(RunShutdown {
                drain: Box::pin(async move { stop_background_subagent_tasks(&context).await }),
                cache,
            }))
        });
        let mut pending = closing.lock().await;
        if let Some(shutdown) = pending.as_mut() {
            shutdown.drain.as_mut().await;
            let _cleanup = pending.take();
            let conversation = self.conversation.read().clone();
            conversation.close().await;
        }
        Ok(())
    }
}
impl FrontendRunRuntime for AgentRuntime {
    fn model_gateway(&self) -> Arc<dyn ModelGateway> {
        self.model_gateway.clone()
    }
}
impl FrontendAgentRun for AgentRun {
    fn context(&self) -> SharedContext {
        self.context.clone()
    }
    fn conversation(&self) -> Arc<dyn ModelConversation> {
        self.conversation.read().clone()
    }
    fn model(&self) -> ModelSelection {
        self.model.read().clone()
    }
    fn set_model(&self, model: ModelSelection) {
        *self.model.write() = model
    }
    fn mode(&self) -> AgentMode {
        *self.mode.read()
    }
    fn set_mode(&self, mode: AgentMode) {
        *self.mode.write() = mode
    }
    fn working_directory(&self) -> PathBuf {
        self.working_directory.clone()
    }
    fn session(&self) -> Option<SharedSession> {
        self.session.read().clone()
    }
    fn runtime(&self) -> Arc<dyn FrontendRunRuntime> {
        self.runtime.clone()
    }
    fn turn_lock(&self) -> Arc<tokio::sync::Mutex<()>> {
        self.turn_lock.clone()
    }
    fn execute(&self, request: AgentRunRequest) -> BoxFuture<'_, LoopResult<TurnResult>> {
        Box::pin(self.execute(request))
    }
    fn replace_conversation(&self, conversation: Arc<dyn ModelConversation>) -> Result<(), String> {
        self.replace_conversation(conversation)
    }
    fn replace_session(&self, session: SharedSession) -> Result<(), String> {
        self.replace_session(session)
    }
    fn close(&self) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(self.close())
    }
}
