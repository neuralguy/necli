use super::prompts::{build_subagent_system_extension, SubagentPromptOptions};
use crate::{
    application::{
        agent::{
            context::SharedContext,
            messages::prepare_tool_result,
            subagent_api::{ExecutorFactory, PromptAssemblerFactory, SystemExtensionOptions},
            subagents::roles::role_has_tool,
        },
        model_access::ApplicationModelAccess,
        model_routes::ModelRouteResolver,
        prompts::builder::PromptBuilder,
        providers::service::ProviderService,
        tools::model_schemas::get_tool_schemas,
        workspace_context::get_working_dir,
    },
    core::{
        model_mapper::truthy,
        models::{
            mode::AgentMode,
            tools::{ToolCall, ToolDescriptor, ToolResult},
            workspace::AgentPreset,
        },
        ports::{
            background::BackgroundProcessControl,
            cancellation::{CancellationSource, CancellationSourceFactory, SubagentControlPort},
            diagnostics::DiagnosticSink,
            events::{EventSink, NullEventSink},
            hooks::HookPort,
            model::ModelGateway,
            settings::SettingsPort,
            tools::{ToolCatalog, ToolExecutor},
        },
    },
    infrastructure::tools::{
        catalog::RegistryToolCatalog,
        executor::{RegistryToolExecutor, WorkingDirectoryContext},
        runtime::{
            catalog::{RegisteredTool, ToolHandler, ToolRegistry},
            expand_result::ExpandResultTool,
            result_cache::ResultCache,
        },
        shell::{ShellTool, SUBAGENT_FOREGROUND_TIMEOUT_SECONDS},
        skill_tool::SkillTool,
    },
};
use futures::future::BoxFuture;
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

pub struct _SubagentCatalog {
    pub registry: Arc<ToolRegistry>,
    pub catalog: Arc<RegistryToolCatalog>,
}
impl _SubagentCatalog {
    pub fn new(registry: Arc<ToolRegistry>, settings: Arc<dyn SettingsPort>) -> Self {
        Self {
            catalog: Arc::new(RegistryToolCatalog::new(registry.clone(), settings, None)),
            registry,
        }
    }
    pub fn available_descriptor(
        &self,
        tool: &RegisteredTool,
        _mode: AgentMode,
    ) -> Option<ToolDescriptor> {
        let descriptor = &tool.descriptor;
        if descriptor.policy.allowed_roles.is_empty()
            || matches!(descriptor.name.as_str(), "plan" | "poll")
            || descriptor.policy.delegation
        {
            return None;
        }
        self.catalog._project_descriptor(tool, AgentMode::AGENT)
    }
    pub fn is_enabled(&self, name: &str) -> bool {
        self.catalog.is_enabled(name)
    }
}
impl ToolCatalog for _SubagentCatalog {
    fn all_descriptors(&self) -> Vec<ToolDescriptor> {
        self.descriptors(AgentMode::PLANNING)
    }
    fn get(&self, name: &str) -> Option<ToolDescriptor> {
        self.all_descriptors().into_iter().find(|d| d.name == name)
    }
    fn descriptors(&self, mode: AgentMode) -> Vec<ToolDescriptor> {
        self.registry
            .values()
            .into_iter()
            .filter(|t| self.is_enabled(&t.descriptor.name))
            .filter_map(|t| self.available_descriptor(&t, mode))
            .collect()
    }
}
pub struct _RoleExecutor {
    pub _delegate: Arc<dyn ToolExecutor>,
    pub _catalog: Arc<_SubagentCatalog>,
    pub _role: String,
    pub _preset: Option<AgentPreset>,
}
impl _RoleExecutor {
    pub fn new(
        delegate: Arc<dyn ToolExecutor>,
        catalog: Arc<_SubagentCatalog>,
        role: &str,
        preset: Option<AgentPreset>,
    ) -> Self {
        Self {
            _delegate: delegate,
            _catalog: catalog,
            _role: role.into(),
            _preset: preset,
        }
    }
    fn rejected(&self, call: &ToolCall) -> Option<ToolResult> {
        let tool = self._catalog.registry.get(&call.tool_name);
        let reason = if tool.is_none()
            || !role_has_tool(&self._role, &call.tool_name, self._preset.as_ref())
            || !self._catalog.is_enabled(&call.tool_name)
            || tool
                .as_ref()
                .and_then(|t| self._catalog.available_descriptor(t, AgentMode::PLANNING))
                .is_none()
        {
            "Tool unavailable for subagent role"
        } else if call.tool_name == "shell" && call.args.get("background").is_some_and(truthy) {
            "Subagent shell cannot run in background"
        } else {
            return None;
        };
        Some(ToolResult {
            name: call.tool_name.clone(),
            status: "error".into(),
            output: reason.into(),
            exit_code: 1,
            ..Default::default()
        })
    }
}
impl ToolExecutor for _RoleExecutor {
    fn execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> BoxFuture<'a, ToolResult> {
        if let Some(result) = self.rejected(&call) {
            Box::pin(async move { result })
        } else {
            self._delegate.execute(call, working_directory)
        }
    }
    fn try_execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> BoxFuture<'a, Result<ToolResult, String>> {
        if let Some(result) = self.rejected(&call) {
            Box::pin(async move { Ok(result) })
        } else {
            self._delegate.try_execute(call, working_directory)
        }
    }
}
struct WorkerScope(Arc<dyn SubagentControlPort>);
impl CancellationSourceFactory for WorkerScope {
    fn call(&self) -> Arc<dyn CancellationSource> {
        self.0.cancel_scope()
    }
}
pub fn system_extension(o: SystemExtensionOptions<'_>) -> Result<Vec<String>, String> {
    build_subagent_system_extension(SubagentPromptOptions {
        preset_name: o.preset_name,
        preset_body: o.preset_body,
        dependency_context: o.dependency_context,
        foreground_timeout_seconds: o.foreground_timeout_seconds,
        role: o.role,
        brief: o.brief,
        goal_items: o.goal_items,
        code: o.code,
        schema: o.schema,
    })
}

#[allow(clippy::too_many_arguments)]
pub fn make_subagent_worker_resources(
    context: &SharedContext,
    registry: Arc<ToolRegistry>,
    settings: Arc<dyn SettingsPort>,
    hooks: Arc<dyn HookPort>,
    diagnostics: Arc<dyn DiagnosticSink>,
    background_process_control: Arc<dyn BackgroundProcessControl>,
    model_gateway: Arc<dyn ModelGateway>,
    worker_event_sink: Option<Arc<dyn EventSink>>,
) -> (
    Arc<_SubagentCatalog>,
    Arc<ApplicationModelAccess>,
    ExecutorFactory,
) {
    let worker_event_sink = worker_event_sink.unwrap_or_else(|| Arc::new(NullEventSink));
    let child_catalog = Arc::new(_SubagentCatalog::new(registry.clone(), settings.clone()));
    let schemas = child_catalog.clone();
    let model_access = Arc::new(ApplicationModelAccess::new(
        Arc::new(move |mode| {
            mode.parse()
                .map(|mode| get_tool_schemas(schemas.as_ref(), mode))
                .unwrap_or_default()
        }),
        model_gateway,
    ));
    let (permission_policy, skills, workspace) = {
        let ctx = context.lock();
        (
            ctx.permission_policy.clone(),
            ctx.skills.clone(),
            PathBuf::from(&ctx.working_dir),
        )
    };
    let make_worker_executor: ExecutorFactory = Arc::new(move |control, role, preset| {
        // Keep the worker registrations independent of handlers capturing the parent context.
        let worker_registry = Arc::new(registry.copy());
        for registration in registry.values() {
            let descriptor = &registration.descriptor;
            if descriptor.policy.delegation || matches!(descriptor.name.as_str(), "plan" | "poll") {
                worker_registry.unregister(&descriptor.name);
            }
        }
        if let Some(mut shell_tool) = worker_registry.get("shell") {
            let shell = ShellTool::new(
                background_process_control.clone(),
                SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
            );
            let worker = control.clone();
            shell_tool.handler = ToolHandler::sync(move |call| {
                shell.execute(
                    call,
                    &get_working_dir(),
                    Some(worker.cancel_scope().as_ref()),
                )
            });
            worker_registry.register(shell_tool);
        }
        if let Some(mut skill_tool) = worker_registry.get("skill") {
            let service = skills.clone().map(SkillTool::new);
            skill_tool.handler = ToolHandler::sync(move |call| {
                service
                    .as_ref()
                    .ok_or("skill tool requires an injected skill service")?
                    .execute(call)
            });
            worker_registry.register(skill_tool);
        }
        let cache = Arc::new(ResultCache::new());
        if let Some(mut tool) = worker_registry.get("expand_tool_result") {
            let expand = ExpandResultTool::new(cache.clone());
            tool.handler = ToolHandler::plain(move |call| expand.execute(call));
            worker_registry.register(tool);
        }
        let worker_catalog = Arc::new(_SubagentCatalog::new(
            worker_registry.clone(),
            settings.clone(),
        ));
        // RegistryToolExecutor accepts a concrete catalog; materialize its worker-mode
        // projection on a private registry instead of altering canonical descriptors.
        let effective = Arc::new(ToolRegistry::new());
        for mut tool in worker_registry.values() {
            if tool.descriptor.policy.allowed_roles.is_empty() {
                continue;
            }
            tool.descriptor
                .policy
                .allowed_modes
                .insert(AgentMode::PLANNING);
            if let Some(schema) = tool.mode_schema.take() {
                tool.mode_schema = Some(Arc::new(move |_| schema(AgentMode::AGENT.value())));
            }
            effective.register(tool);
        }
        let effective_catalog = Arc::new(RegistryToolCatalog::new(
            effective.clone(),
            settings.clone(),
            None,
        ));
        let worker_executor = Arc::new(RegistryToolExecutor {
            registry: effective,
            catalog: effective_catalog,
            permission_policy: permission_policy.clone(),
            event_sink: worker_event_sink.clone(),
            hooks: hooks.clone(),
            diagnostics: diagnostics.clone(),
            cancellation_factory: Arc::new(WorkerScope(control)),
            mode: AgentMode::PLANNING,
            handler_context: Arc::new(WorkingDirectoryContext),
            bind_cancellation: Arc::new(|_| {}),
            prepare_result: Some(Arc::new(move |result| {
                prepare_tool_result(result, cache.as_ref());
                if result.status == "error" {
                    result.model_output = Some(format!(
                        "[error exit={}]\n{}",
                        result.exit_code,
                        result.model_output.as_deref().unwrap_or("")
                    ))
                }
            })),
            sandbox_workspace: Some(workspace.clone()),
        });
        Arc::new(_RoleExecutor::new(
            worker_executor,
            worker_catalog,
            role,
            preset.cloned(),
        ))
    });
    (child_catalog, model_access, make_worker_executor)
}

#[derive(Clone)]
pub struct SubagentHandlerConfig {
    pub registry: Arc<ToolRegistry>,
    pub settings: Arc<dyn SettingsPort>,
    pub hooks: Arc<dyn HookPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cancellation_factory: Arc<dyn CancellationSourceFactory>,
    pub background_process_control: Arc<dyn BackgroundProcessControl>,
    pub model_gateway: Arc<dyn ModelGateway>,
    pub model_routes: Arc<ModelRouteResolver>,
    pub providers: Arc<ProviderService>,
    pub prompt_assembler_factory: PromptAssemblerFactory,
    pub prompt_builder: Arc<PromptBuilder>,
    pub scratch_root: PathBuf,
    pub workflow_root: PathBuf,
}

/// Bind a run-specific delegation tool to the shared catalog and project stores.
pub fn make_subagent_handler_factory(
    config: SubagentHandlerConfig,
) -> super::run_tools::SubagentHandlerFactory {
    use super::{
        presets::create_preset_service, run_tools::DelegationHandler,
        workspace::create_workspace_provisioner,
    };
    use crate::{
        application::agent::{
            subagent_api::SubagentDependencies, subagents::scheduler::SubagentScheduler,
        },
        infrastructure::{
            persistence::workflows::WorkflowRepository,
            subagents::progress::ProgressStoreFactory,
            tools::{subagent::SubagentTool, workflow::WorkflowTool},
        },
    };
    let preset_service = Arc::new(create_preset_service());
    let store_factory = Arc::new(ProgressStoreFactory::new(config.scratch_root));
    let provisioner = create_workspace_provisioner();
    let workflows = WorkflowRepository::new(config.workflow_root);
    Arc::new(move |context, model, background, mode| {
        let (catalog, model_access, executor_factory) = make_subagent_worker_resources(
            context,
            config.registry.clone(),
            config.settings.clone(),
            config.hooks.clone(),
            config.diagnostics.clone(),
            config.background_process_control.clone(),
            config.model_gateway.clone(),
            None,
        );
        let dependencies = SubagentDependencies {
            provisioner: provisioner.clone(),
            preset_service: preset_service.clone(),
            scheduler: Arc::new(SubagentScheduler),
            model_access,
            routes: config.model_routes.clone(),
            providers: config.providers.clone(),
            prompt_assembler_factory: config.prompt_assembler_factory.clone(),
            prompt_builder: config.prompt_builder.clone(),
            build_system_extension: Arc::new(system_extension),
            catalog,
            executor_factory,
            foreground_timeout_seconds: SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
            diagnostics: config.diagnostics.clone(),
        };
        let tool = SubagentTool::new(
            context,
            model.clone(),
            background,
            mode,
            config.cancellation_factory.clone(),
            dependencies,
            store_factory.clone(),
        )?;
        if mode == AgentMode::SWARM {
            let workflow = WorkflowTool::new(tool, workflows.clone());
            Ok(DelegationHandler {
                handler: workflow.handler(),
                prepare: Some(workflow.preparer()),
            })
        } else {
            Ok(DelegationHandler {
                handler: tool.handler(),
                prepare: None,
            })
        }
    })
}
