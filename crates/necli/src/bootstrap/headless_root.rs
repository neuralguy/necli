use super::{
    container::ApplicationContainer,
    context_pruning::make_prune_options,
    lifecycle::{ApplicationLifecycle, LifecycleIntegrations},
    model_invocation::{build_api_session, create_model_helpers},
    model_routes::create_model_route_resolver,
    observability::{create_diagnostics, create_telemetry},
    prompts::create_prompt_context_assembler,
    providers::{create_provider_services, ProviderServices},
    run_tools::{
        BackgroundCancellationFactory, RegistryRunToolServicesFactory, SubagentHandlerFactory,
    },
    session::create_session_service,
    tool_registry::create_builtin_tool_registry,
};
use crate::{
    application::{
        agent::{runtime::AgentRuntime, sanitizer::sanitize_response},
        conversation::{ApiSession, ImageReader, SharedApiSession},
        frontend::contracts::FrontendAgentRun,
        model_helpers::ModelHelperService,
        model_invocation::{
            ApplicationModelConversation, ApplicationModelGateway, DescribeImages,
            ModelInvocationService,
        },
        model_routes::ModelRouteResolver,
        prompts::builder::PromptBuilder,
        tools::model_schemas::model_tool_schemas,
    },
    core::{
        models::{
            agent::{AgentMode, ModelSelection},
            primitives::JsonMap,
            prompts::PromptTemplates,
        },
        ports::{
            background::BackgroundProcessControl, events::NullEventSink,
            frontend_settings::PermissionSettings, model::ModelGateway,
            result_cache::ResultCachePort, settings::SettingsPort,
        },
    },
    infrastructure::{
        configuration::{
            paths::{
                resource_path, APIS_FILE, BASE_DIR, SESSIONS_DIR, USER_PROMPTS_DIR,
                USER_PROMPT_FILE,
            },
            permissions::PermissionSettingsAdapter,
            settings::SettingsAdapter,
        },
        filesystem::{images::read_images, watcher::WorkspaceFileStateReader},
        hooks::runtime::RuntimeHooks,
        persistence::user_prompts::FileUserPromptRepository,
        providers::{
            config::ApiConfiguration, model_gateway::ProviderModelGateway,
            pricing::FrontendModelStatistics, subq::SubQDecisionService,
        },
        session::{notes::FileSessionNotesRepository, token_counter::LocalTokenCounter},
        skills::filesystem::FilesystemSkillRepository,
        tools::{
            catalog::RegistryToolCatalog,
            executor::{RegistryToolExecutor, WorkingDirectoryContext},
            runtime::{
                background::BackgroundSupervisor, catalog::ToolRegistry, result_cache::ResultCache,
            },
        },
    },
    interfaces::headless::{
        bootstrap::HeadlessRunDependencies,
        command::{HeadlessInvocation, PreparedHeadless},
        server::{serve, ServeInvocation, ServeOptions, ServerError, ServerRun},
    },
    resources::prompts::base,
};
use parking_lot::Mutex;
use serde_json::Value;
use std::{path::PathBuf, sync::Arc};

pub type IntegrationFactory =
    Arc<dyn Fn(Arc<ToolRegistry>) -> Arc<dyn LifecycleIntegrations> + Send + Sync>;
pub type ApiSessionFactory = Arc<dyn Fn(&str, &str) -> ApiSession + Send + Sync>;
pub type ModelHelperFactory = Arc<dyn Fn(SharedApiSession) -> ModelHelperService + Send + Sync>;

/// Carry shared production composition to the selected frontend.
pub struct RuntimeComposition {
    pub container: ApplicationContainer,
    pub lifecycle: Arc<ApplicationLifecycle>,
    pub settings: Arc<dyn SettingsPort>,
    pub provider_bundle: ProviderServices,
    pub provider_gateway: Arc<dyn ModelGateway>,
    pub permissions: Arc<PermissionSettingsAdapter>,
    pub user_prompts: Arc<FileUserPromptRepository>,
    pub routes: Arc<ModelRouteResolver>,
    pub make_api_session: ApiSessionFactory,
    pub make_helpers: ModelHelperFactory,
    pub registry: Arc<ToolRegistry>,
    pub background: Arc<BackgroundSupervisor>,
    pub cancellation_factory: Arc<BackgroundCancellationFactory>,
    pub scratch_root: PathBuf,
}

type MakeInvoker = Arc<
    dyn Fn(SharedApiSession, Option<Arc<dyn ResultCachePort>>) -> ModelInvocationService
        + Send
        + Sync,
>;

pub fn create_runtime_composition(
    settings: Arc<dyn SettingsPort>,
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
) -> RuntimeComposition {
    create_runtime_composition_with_session_observer(
        settings,
        make_integrations,
        subagent_handlers,
        None,
    )
}
/// Compose with an optional observer on this invocation's session repository.
pub fn create_runtime_composition_with_session_observer(
    settings: Arc<dyn SettingsPort>,
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
    session_observer: Option<crate::infrastructure::persistence::session_payloads::SessionObserver>,
) -> RuntimeComposition {
    use crate::{
        application::sessions::service::SessionService,
        infrastructure::persistence::sessions::JsonSessionRepository,
    };
    let registry = create_builtin_tool_registry();
    let catalog = Arc::new(RegistryToolCatalog::new(
        registry.clone(),
        settings.clone(),
        None,
    ));
    let lifecycle =
        ApplicationLifecycle::new(registry.clone(), make_integrations(registry.clone()));
    let diagnostics = Arc::new(create_diagnostics());
    let telemetry = create_telemetry();
    let events = Arc::new(NullEventSink);
    let background = Arc::new(BackgroundSupervisor::new(events.clone()));
    let processes: Arc<dyn BackgroundProcessControl> = background.clone();
    let cancellation_factory = Arc::new(BackgroundCancellationFactory {
        processes: processes.clone(),
    });
    let hooks = Arc::new(RuntimeHooks);
    let permissions = Arc::new(PermissionSettingsAdapter::new());
    let provider_bundle = create_provider_services(
        Arc::new(ApiConfiguration::new(APIS_FILE.clone())),
        settings.clone(),
        resource_path(&["apis", "definitions"]),
    );
    let registry_ref = provider_bundle.registry.clone();
    let gateway: Arc<dyn ModelGateway> = Arc::new(ProviderModelGateway::new(
        Arc::new(move |provider, model, kwargs| registry_ref.get_provider(provider, model, kwargs)),
        settings.clone(),
        None,
    ));
    let token_counter = Arc::new(LocalTokenCounter);
    let pricing = Arc::new(FrontendModelStatistics::new(
        provider_bundle.admin.clone(),
        settings.clone(),
    ));
    let sessions = match session_observer {
        Some(observer) => SessionService::new(
            Arc::new(
                JsonSessionRepository::new(SESSIONS_DIR.clone(), token_counter.clone())
                    .with_observer(observer),
            ),
            pricing,
            token_counter.clone(),
        ),
        None => create_session_service(&SESSIONS_DIR, pricing, token_counter.clone()),
    };
    let skills = Arc::new(FilesystemSkillRepository::new());
    let user_prompts = Arc::new(FileUserPromptRepository::new(
        USER_PROMPTS_DIR.clone(),
        USER_PROMPT_FILE.clone(),
        settings.clone(),
    ));
    let prompt_builder = Arc::new(PromptBuilder::new(PromptTemplates {
        role: base::ROLE.into(),
        role_enforcement: base::ROLE_ENFORCEMENT.into(),
        base: (*base::BASE).clone(),
        mode_planning: base::MODE_PLANNING.into(),
        subagents_agent: base::SUBAGENTS_AGENT.into(),
        subagents_swarm: base::SUBAGENTS_SWARM.into(),
    }));
    let assembler_factory = {
        let settings = settings.clone();
        let user_prompts = user_prompts.clone();
        let skills = skills.clone();
        Arc::new(move || {
            create_prompt_context_assembler(settings.clone(), user_prompts.clone(), skills.clone())
        })
    };
    let routes = Arc::new(create_model_route_resolver(
        settings.clone(),
        provider_bundle.admin.clone(),
    ));
    let read_images: ImageReader = Arc::new(read_images);
    let make_api_session: ApiSessionFactory = {
        let gateway = gateway.clone();
        let images = read_images.clone();
        Arc::new(move |provider, model| {
            build_api_session(provider, model, gateway.clone(), Some(images.clone()))
        })
    };
    let make_helpers: ModelHelperFactory = {
        let routes = routes.clone();
        let diagnostics = diagnostics.clone();
        let images = read_images.clone();
        Arc::new(move |session| {
            create_model_helpers(session, routes.clone(), diagnostics.clone(), images.clone())
        })
    };
    let make_invoker: MakeInvoker = {
        let settings = settings.clone();
        let diagnostics = diagnostics.clone();
        let routes = routes.clone();
        let make_helpers = make_helpers.clone();
        Arc::new(move |session, cache| {
            let describe_images: Option<DescribeImages> =
                routes.configured_route("image").map(|_| {
                    let helper = make_helpers(session.clone());
                    Arc::new(move |paths: Vec<PathBuf>| {
                        let helper = helper.clone();
                        Box::pin(async move { helper.describe_images(&paths).await })
                            as futures::future::BoxFuture<'static, Result<String, String>>
                    }) as DescribeImages
                });
            let owns_cache = cache.is_none();
            let cache = cache.unwrap_or_else(|| Arc::new(ResultCache::new()));
            let prune = make_prune_options(settings.clone(), session.clone());
            ModelInvocationService::new(
                session,
                diagnostics.clone(),
                cache,
                read_images.clone(),
                Arc::new(sanitize_response),
                prune,
                describe_images,
                routes.image_mode(),
                owns_cache,
            )
        })
    };
    let subagent_handlers = subagent_handlers.or_else(|| {
        Some(super::subagents::make_subagent_handler_factory(
            super::subagents::SubagentHandlerConfig {
                registry: registry.clone(),
                settings: settings.clone(),
                hooks: hooks.clone(),
                diagnostics: diagnostics.clone(),
                cancellation_factory: cancellation_factory.clone(),
                background_process_control: processes.clone(),
                model_gateway: gateway.clone(),
                model_routes: routes.clone(),
                providers: provider_bundle.providers.clone(),
                prompt_assembler_factory: assembler_factory.clone(),
                prompt_builder: prompt_builder.clone(),
                scratch_root: BASE_DIR.join("subagents"),
                workflow_root: BASE_DIR.join("workflow"),
            },
        ))
    });
    let model_gateway = Arc::new(ApplicationModelGateway::new(
        gateway.clone(),
        {
            let make_invoker = make_invoker.clone();
            Arc::new(move |session| make_invoker(session, None))
        },
        Arc::new(model_tool_schemas),
    ));
    let baseline_executor = Arc::new(RegistryToolExecutor {
        registry: registry.clone(),
        catalog: catalog.clone(),
        permission_policy: None,
        event_sink: events.clone(),
        hooks: hooks.clone(),
        diagnostics: diagnostics.clone(),
        cancellation_factory: cancellation_factory.clone(),
        mode: AgentMode::Agent,
        handler_context: Arc::new(WorkingDirectoryContext),
        bind_cancellation: Arc::new(|_| {}),
        prepare_result: None,
        sandbox_workspace: None,
    });
    let runtime = Arc::new(AgentRuntime::new(
        model_gateway,
        background.clone(),
        events,
        catalog,
        baseline_executor,
        diagnostics.clone(),
        telemetry,
        Arc::new(SubQDecisionService::new(settings.clone())),
    ));
    let run_tools = RegistryRunToolServicesFactory {
        registry: registry.clone(),
        settings: settings.clone(),
        hooks: hooks.clone(),
        diagnostics,
        cancellation_factory: cancellation_factory.clone(),
        session_repository: Some(sessions.repository.clone()),
        background_process_control: Some(processes),
        subagent_handler_factory: subagent_handlers,
        file_delivery_registration: Some(Arc::new(
            crate::infrastructure::tools::telegram_send::create_telegram_send_tool,
        )),
    }
    .into_factory();
    let container = ApplicationContainer {
        runtime,
        session_service: sessions,
        skill_repository: skills,
        prompt_builder,
        prompt_assembler_factory: assembler_factory,
        run_tools,
        conversation_factory: Arc::new(move |session, _event_sink, cache| {
            let invoker = make_invoker(session.clone(), Some(cache));
            Ok(Arc::new(ApplicationModelConversation::new(
                session,
                invoker,
                Arc::new(model_tool_schemas),
            )))
        }),
        hooks,
        token_counter,
        session_notes: Arc::new(FileSessionNotesRepository),
        file_state: Arc::new(WorkspaceFileStateReader),
    };
    RuntimeComposition {
        container,
        lifecycle,
        settings,
        provider_bundle,
        provider_gateway: gateway,
        permissions,
        user_prompts,
        routes,
        make_api_session,
        make_helpers,
        registry,
        background,
        cancellation_factory,
        scratch_root: BASE_DIR.join("subagents"),
    }
}

/// Compose a dynamic, private command override table over the normal settings.
struct InvocationSettings {
    base: SettingsAdapter,
    overrides: Arc<Mutex<JsonMap>>,
}
impl SettingsPort for InvocationSettings {
    fn get(&self, key: &str, default: Value) -> Value {
        self.overrides
            .lock()
            .get(key)
            .cloned()
            .unwrap_or_else(|| self.base.get(key, default))
    }
    fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        self.base.set_value(key, value)
    }
    fn set_values(&self, values: JsonMap) -> Result<(), String> {
        self.base.set_values(values)
    }
}

pub fn build_headless_invocation(
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
) -> Result<HeadlessInvocation, String> {
    let settings_overrides = Arc::new(Mutex::new(JsonMap::new()));
    let settings = Arc::new(InvocationSettings {
        base: SettingsAdapter::for_invocation(None),
        overrides: settings_overrides.clone(),
    });
    let composition =
        create_runtime_composition(settings.clone(), make_integrations, subagent_handlers);
    composition.lifecycle.initialize_data()?;
    let container = Arc::new(composition.container);
    let open_runtime = {
        let lifecycle = composition.lifecycle.clone();
        let runtime = container.runtime.clone();
        Arc::new(move || {
            let lifecycle = lifecycle.clone();
            let runtime = runtime.clone();
            Box::pin(async move {
                lifecycle.attach_runtime(runtime)?;
                lifecycle.start(false).await.map(|_| ())
            }) as futures::future::BoxFuture<'static, Result<(), String>>
        })
    };
    let close_runtime = {
        let lifecycle = composition.lifecycle.clone();
        Arc::new(move || {
            let lifecycle = lifecycle.clone();
            Box::pin(async move { lifecycle.close().await })
                as futures::future::BoxFuture<'static, Result<(), String>>
        })
    };
    let services = HeadlessRunDependencies {
        providers: composition.provider_bundle.providers,
        settings: settings.clone(),
        settings_overrides,
        create_agent_run: Arc::new(move |opts| {
            container
                .create_agent_run(opts)
                .map(|run| run as Arc<dyn FrontendAgentRun>)
        }),
    };
    let selection = ModelSelection {
        provider_id: settings
            .get("active_api", "".into())
            .as_str()
            .unwrap_or_default()
            .into(),
        model_id: settings
            .get("active_api_model", "".into())
            .as_str()
            .unwrap_or_default()
            .into(),
        display_name: String::new(),
    };
    Ok(HeadlessInvocation {
        services,
        selection,
        permissions: composition.permissions as Arc<dyn PermissionSettings>,
        api_session: None,
        open_runtime,
        close_runtime,
    })
}

pub fn build_serve_invocation<'a>(
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
) -> ServeInvocation<'a> {
    ServeInvocation::Start(Box::new(move |options| {
        Box::pin(async move {
            serve(options, move |options: &ServeOptions| {
                let invocation =
                    build_headless_invocation(make_integrations.clone(), subagent_handlers.clone())
                        .map_err(ServerError::Execution)?;
                PreparedHeadless::from_server(invocation, options)
                    .map(|run| Box::new(run) as Box<dyn ServerRun>)
                    .map_err(ServerError::Configuration)
            })
            .await
            .map_err(|e| e.to_string())
        })
    }))
}
