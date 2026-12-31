use super::{
    frontend::create_frontend_runtime,
    planning::{create_plan_service, TransientPlanRepository},
    presets::create_preset_service,
    skills::create_skill_service,
};
pub use crate::application::frontend::contracts::AgentRunOptions;
use crate::{
    application::{
        agent::{
            dependencies::RunToolServicesFactory,
            headless_services::{unrecorded_continuation, CallbackDelivery},
            runner::{AgentRun, AgentRunConfig},
            runtime::AgentRuntime,
        },
        conversation::SharedApiSession,
        frontend::{
            contracts::{FrontendAgentRun, InvalidateModelCallback},
            dependencies::{FrontendServices, ModeChangedCallback, ModelChangedCallback},
        },
        integrations::service::IntegrationService,
        planning::service::PlanService,
        prompts::{assembler::PromptContextAssembler, builder::PromptBuilder},
        providers::service::ProviderService,
        sessions::service::SessionService,
        tools::service::ToolService,
    },
    core::{
        models::agent::ModelSelection,
        ports::{
            events::{CompositeEventSink, EventSink},
            frontend_settings::PermissionSettings,
            hooks::HookPort,
            model::ModelConversation,
            result_cache::ResultCachePort,
            session_notes::SessionNotesRepository,
            settings::SettingsPort,
            skills::SkillRepository,
            tokens::TokenCounter,
            workspace::FileStateReader,
        },
    },
    infrastructure::{
        configuration::frontend::PinnedSessionsAdapter, git::GitRepository as GitRepositoryAdapter,
        observability::event_telemetry::TypedEventTelemetry, plugins::FilesystemPluginManager,
        providers::pricing::FrontendModelStatistics, tools::runtime::result_cache::ResultCache,
    },
};
use parking_lot::Mutex;
use std::{path::PathBuf, sync::Arc};

pub type PromptAssemblerFactory = Arc<dyn Fn() -> PromptContextAssembler + Send + Sync>;
pub type ConversationFactory = Arc<
    dyn Fn(
            SharedApiSession,
            Arc<dyn EventSink>,
            Arc<dyn ResultCachePort>,
        ) -> Result<Arc<dyn ModelConversation>, String>
        + Send
        + Sync,
>;

/// Own shared runtime infrastructure and create fully composed agent runs.
#[derive(Clone)]
pub struct ApplicationContainer {
    pub runtime: Arc<AgentRuntime>,
    pub session_service: SessionService,
    pub skill_repository: Arc<dyn SkillRepository>,
    pub prompt_builder: Arc<PromptBuilder>,
    pub prompt_assembler_factory: PromptAssemblerFactory,
    pub run_tools: RunToolServicesFactory,
    pub conversation_factory: ConversationFactory,
    pub hooks: Arc<dyn HookPort>,
    pub token_counter: Arc<dyn TokenCounter>,
    pub session_notes: Arc<dyn SessionNotesRepository>,
    pub file_state: Arc<dyn FileStateReader>,
}
impl ApplicationContainer {
    pub fn create_agent_run(&self, options: AgentRunOptions) -> Result<Arc<AgentRun>, String> {
        let AgentRunOptions {
            provider_id,
            model_id,
            display_name,
            working_directory,
            mode,
            session,
            api_session,
            event_sink,
            permission_policy,
            subagent_max_concurrency,
            interaction_port,
            delivery,
            continuation,
            working_round,
            background,
        } = options;
        let sink = event_sink.unwrap_or_else(|| self.runtime.event_sink.clone());
        let telemetry_projection = Arc::new(TypedEventTelemetry::new(
            self.runtime.telemetry.sink.clone(),
        ));
        let sink = Arc::new(CompositeEventSink::new(vec![sink, telemetry_projection]));
        let selection = ModelSelection {
            provider_id,
            model_id,
            display_name,
        };
        let result_cache = Arc::new(ResultCache::try_new().map_err(|e| e.to_string())?);
        let conversation = api_session
            .map(|s| (self.conversation_factory)(s, sink.clone(), result_cache.clone()))
            .transpose()?;
        let directory = PathBuf::from(if working_directory.is_empty() {
            "."
        } else {
            &working_directory
        });
        let plan_service = match &session {
            Some(session) => {
                create_plan_service(self.session_service.location(&session.lock(), true)?)
            }
            None => PlanService::new(Arc::new(TransientPlanRepository)),
        };
        let assembler = (self.prompt_assembler_factory)();
        let active_delivery = delivery.unwrap_or_else(|| Arc::new(CallbackDelivery));
        let active_continuation = continuation.unwrap_or_else(|| Arc::new(unrecorded_continuation));
        let skill_service = create_skill_service(
            self.skill_repository.clone(),
            self.runtime.diagnostics.clone(),
        );
        AgentRun::new(AgentRunConfig {
            runtime: self.runtime.clone(),
            model: selection,
            working_directory: directory,
            mode: mode.parse()?,
            session,
            conversation,
            event_sink: Some(sink),
            permission_policy,
            subagent_max_concurrency,
            interaction_port,
            engine: None,
            delivery: active_delivery,
            continuation: active_continuation,
            working_round,
            background,
            hooks: self.hooks.clone(),
            result_cache,
            token_counter: self.token_counter.clone(),
            session_notes: self.session_notes.clone(),
            file_state: self.file_state.clone(),
            prompt_assembler: Arc::new(assembler),
            prompt_builder: self.prompt_builder.clone(),
            run_tools: self.run_tools.clone(),
            plan_service: Some(Arc::new(Mutex::new(plan_service))),
            session_service: Some(self.session_service.clone()),
            skills: Some(Arc::new(skill_service)),
        })
    }

    /// Expose one explicitly bound frontend bundle from the owned composition root.
    #[allow(clippy::too_many_arguments)]
    pub fn frontend_services<R, M, L>(
        &self,
        agent_run: Arc<dyn FrontendAgentRun>,
        providers: Arc<ProviderService>,
        tools: Arc<ToolService>,
        integrations: Arc<Mutex<IntegrationService<R, M, L>>>,
        settings: Arc<dyn SettingsPort>,
        permissions: Option<Arc<dyn PermissionSettings>>,
        invalidate_model_callback: InvalidateModelCallback,
        on_model_changed: Option<ModelChangedCallback>,
        on_mode_changed: Option<ModeChangedCallback>,
    ) -> FrontendServices<R, M, L> {
        let (frontend_runtime, frontend_sessions) = create_frontend_runtime(
            agent_run,
            self.session_service.clone(),
            invalidate_model_callback,
            on_model_changed,
            on_mode_changed,
        );
        let model_stats = Arc::new(FrontendModelStatistics::new(
            providers.admin.clone(),
            settings.clone(),
        ));
        let container = self.clone();
        FrontendServices {
            providers,
            model_stats,
            diagnostics: self.runtime.diagnostics.clone(),
            git: Arc::new(GitRepositoryAdapter),
            tools,
            sessions: Arc::new(frontend_sessions),
            runtime: Arc::new(frontend_runtime),
            integrations,
            settings,
            plugins: Some(Arc::new(FilesystemPluginManager::default())),
            background: self.runtime.background.clone(),
            create_agent_run: Arc::new(move |opts| {
                Ok(container.create_agent_run(opts)? as Arc<dyn FrontendAgentRun>)
            }),
            pinned: Some(Arc::new(PinnedSessionsAdapter)),
            permissions,
            presets: Some(Arc::new(create_preset_service())),
        }
    }
}
