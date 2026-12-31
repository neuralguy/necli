use crate::{
    application::agent::{
        context::SharedContext,
        dependencies::{RunToolServices, RunToolServicesFactory},
        messages::prepare_tool_result,
    },
    application::workspace_context::{sandbox_roots, use_sandbox},
    core::{
        models::{
            agent::{AgentMode, ModelSelection},
            tools::ToolResult,
        },
        ports::{
            background::BackgroundProcessControl,
            cancellation::{CancellationSource, CancellationSourceFactory},
            diagnostics::DiagnosticSink,
            hooks::HookPort,
            interaction::{FileDeliveryPort, UserInteractionPort},
            session::SessionRepository,
            settings::SettingsPort,
        },
    },
    infrastructure::tools::{
        catalog::RegistryToolCatalog,
        executor::{PrepareResult, RegistryToolExecutor, WorkingDirectoryContext},
        files::read::read,
        plan::PlanTool,
        poll::PollTool,
        runtime::{
            cancellation::CancellationScope,
            catalog::{Prepare, RegisteredTool, ToolHandler, ToolRegistry},
            expand_result::ExpandResultTool,
        },
        search_sessions::SearchSessionsTool,
        shell::ShellTool,
        skill_tool::SkillTool,
        tasks::TasksTool,
    },
};
use std::{path::PathBuf, sync::Arc};

pub struct BackgroundCancellationFactory {
    pub processes: Arc<dyn BackgroundProcessControl>,
}

impl CancellationSourceFactory for BackgroundCancellationFactory {
    fn call(&self) -> Arc<dyn CancellationSource> {
        Arc::new(CancellationScope::new(self.processes.clone()))
    }
}

pub struct DelegationHandler {
    pub handler: ToolHandler,
    pub prepare: Option<Prepare>,
}
pub type SubagentHandlerFactory = Arc<
    dyn Fn(&SharedContext, &ModelSelection, bool, AgentMode) -> Result<DelegationHandler, String>
        + Send
        + Sync,
>;
pub type FileDeliveryRegistration =
    Arc<dyn Fn(Arc<dyn FileDeliveryPort>) -> RegisteredTool + Send + Sync>;

/// Bind run-local stateful handlers to a private copy of registrations.
#[derive(Clone)]
pub struct RegistryRunToolServicesFactory {
    pub registry: Arc<ToolRegistry>,
    pub settings: Arc<dyn SettingsPort>,
    pub hooks: Arc<dyn HookPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cancellation_factory: Arc<dyn CancellationSourceFactory>,
    pub session_repository: Option<Arc<dyn SessionRepository>>,
    pub background_process_control: Option<Arc<dyn BackgroundProcessControl>>,
    pub subagent_handler_factory: Option<SubagentHandlerFactory>,
    pub file_delivery_registration: Option<FileDeliveryRegistration>,
}

impl RegistryRunToolServicesFactory {
    pub fn create(
        &self,
        context: SharedContext,
        model: ModelSelection,
        interaction: Option<Arc<dyn UserInteractionPort>>,
        background: bool,
        file_delivery: Option<Arc<dyn FileDeliveryPort>>,
    ) -> Result<RunToolServices, String> {
        let registry = Arc::new(self.registry.copy());
        if let (Some(registration), Some(delivery)) = (
            &self.file_delivery_registration,
            file_delivery.filter(|p| p.can_send_files()),
        ) {
            registry.register(registration(delivery));
        }
        let (mode, event_sink, permission_policy, result_cache, plan_service, skills, compressor) = {
            let ctx = context.lock();
            (
                ctx.mode.parse::<AgentMode>().map_err(|e| e.to_string())?,
                ctx.event_handler.clone(),
                ctx.permission_policy.clone(),
                ctx.result_cache.clone(),
                ctx.plan_service.clone(),
                ctx.skills.clone(),
                ctx.history_compressor.clone(),
            )
        };
        if self.settings.get("reasoning_effort", "".into()) == "persistent" {
            let conversation = context.lock().conversation.clone();
            if let Some(conversation) = conversation {
                if conversation.try_capabilities()?.persistent_clock {
                    let weak = Arc::downgrade(&context);
                    crate::infrastructure::tools::clock::register(&registry, move || {
                        weak.upgrade().is_none_or(|ctx| ctx.lock().interrupted)
                    });
                }
            }
        }
        let catalog = Arc::new(RegistryToolCatalog::new(
            registry.clone(),
            self.settings.clone(),
            Some(mode),
        ));
        let bind = |name: &str, handler: ToolHandler| {
            if let Some(mut original) = registry.get(name) {
                original.handler = handler;
                registry.register(original);
            }
        };
        let web_settings = self.settings.clone();
        bind(
            "web_search",
            ToolHandler::plain(move |call| {
                let config = crate::application::tools::web_search::WebSearchConfig::load(
                    web_settings.as_ref(),
                );
                crate::infrastructure::tools::web::web_search::configured_search(call, &config)
            }),
        );
        if registry.contains("compress_history") {
            if let Some(compressor) = compressor {
                bind(
                    "compress_history",
                    ToolHandler::Async(Arc::new(move |call, _| {
                        let compressor = compressor.clone();
                        Box::pin(async move {
                            let text = call
                                .args
                                .get("text")
                                .and_then(|v| v.as_str())
                                .ok_or("text")?
                                .to_owned();
                            let stats = compressor(text).await?;
                            let compressed = stats.is_some();
                            let mut data = serde_json::Map::new();
                            if let Some(stats) = stats {
                                data.insert("context_tokens_before".into(), stats.before.into());
                                data.insert("context_tokens_after".into(), stats.after.into());
                            }
                            Ok(ToolResult {
                                name: call.tool_name,
                                status: if compressed { "ok" } else { "error" }.into(),
                                output: if compressed {
                                    "History compressed successfully. Continue the current task"
                                } else {
                                    "History was not compressed"
                                }
                                .into(),
                                command: call.command,
                                exit_code: i64::from(!compressed),
                                data,
                                ..Default::default()
                            })
                        })
                    })),
                );
            } else {
                registry.unregister("compress_history");
            }
        }
        if registry.contains("expand_tool_result") {
            let cache = result_cache
                .clone()
                .ok_or("expand_tool_result requires the run-owned result cache")?;
            let expand = ExpandResultTool::new(cache);
            bind(
                "expand_tool_result",
                ToolHandler::plain(move |call| expand.execute(call)),
            );
        }
        if registry.contains("plan") {
            let service =
                plan_service.ok_or("plan tool requires an injected run-owned plan service")?;
            let plan = PlanTool::new(service, event_sink.clone());
            bind("plan", ToolHandler::sync(move |call| plan.execute(call)));
        }
        if registry.contains("poll") {
            if let Some(interaction) = interaction {
                let poll = Arc::new(PollTool::new(interaction));
                bind(
                    "poll",
                    ToolHandler::Async(Arc::new(move |call, _| {
                        let poll = poll.clone();
                        Box::pin(async move { poll.execute(&call).await })
                    })),
                );
            } else {
                registry.unregister("poll");
            }
        }
        if registry.contains("skill") {
            let skill =
                SkillTool::new(skills.ok_or("skill tool requires an injected skill service")?);
            bind("skill", ToolHandler::sync(move |call| skill.execute(call)));
        }
        if registry.contains("search_sessions") {
            let search = SearchSessionsTool::new(
                self.session_repository
                    .clone()
                    .ok_or("search_sessions tool requires an injected session repository")?,
            );
            let ctx = Arc::downgrade(&context);
            bind(
                "search_sessions",
                ToolHandler::sync(move |call| {
                    let session_id = ctx
                        .upgrade()
                        .map(|ctx| ctx.lock().session_id.clone())
                        .unwrap_or_default();
                    search.execute(call, &session_id)
                }),
            );
        }
        let sessions = self.session_repository.clone();
        let ctx = Arc::downgrade(&context);
        let attachments = move || -> Result<Option<PathBuf>, String> {
            let Some(sessions) = &sessions else {
                return Ok(None);
            };
            let ctx = ctx.upgrade().ok_or("Session context closed")?;
            let id = ctx.lock().session_id.clone();
            if id.is_empty() {
                return Ok(None);
            }
            let path = sessions.location(&id, false)?.join("attachments");
            match path.symlink_metadata() {
                Ok(metadata) => Ok(metadata.is_dir().then_some(path)),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
                Err(error) => Err(error.to_string()),
            }
        };
        let read_attachments = attachments.clone();
        bind(
            "read",
            ToolHandler::sync(move |call| {
                if let Some(mut roots) = sandbox_roots() {
                    roots.extend(read_attachments()?);
                    return use_sandbox(Some(roots), || read(call));
                }
                read(call)
            }),
        );
        if registry.contains("shell") {
            let processes = self
                .background_process_control
                .clone()
                .ok_or("shell tool requires an injected background process controller")?;
            let timeout = self
                .settings
                .get("shell_foreground_timeout_seconds", 60.into())
                .as_f64()
                .unwrap_or(60.0);
            let shell = ShellTool::new(processes, timeout);
            let ctx = Arc::downgrade(&context);
            bind(
                "shell",
                ToolHandler::sync(move |call| {
                    let ctx = ctx.upgrade().ok_or("Shell context closed")?;
                    let (path, cancellation) = {
                        let ctx = ctx.lock();
                        (
                            PathBuf::from(&ctx.working_dir),
                            ctx.tool_cancel_scope.clone(),
                        )
                    };
                    let input = if sandbox_roots().is_some() {
                        attachments()?
                    } else {
                        None
                    };
                    shell.execute_with_attachments(
                        call,
                        &path,
                        cancellation.as_deref(),
                        input.as_deref(),
                    )
                }),
            );
        }

        if registry.contains("tasks") {
            let processes = self
                .background_process_control
                .clone()
                .ok_or("tasks tool requires an injected background process controller")?;
            let subagents = context.lock().subagent_activity.clone();
            let tasks = Arc::new(TasksTool::new(processes, subagents));
            bind(
                "tasks",
                ToolHandler::Async(Arc::new(move |call, _| {
                    let tasks = tasks.clone();
                    Box::pin(async move { tasks.execute(&call).await })
                })),
            );
        }

        let name = match mode.value() {
            "agent" => Some("subagent"),
            "swarm" => Some("workflow"),
            _ => None,
        };
        if let Some(name) = name {
            if let Some(mut registration) = registry.get(name) {
                let handler = self.subagent_handler_factory.as_ref().ok_or_else(|| {
                    format!("{name} tool requires an explicitly composed handler factory")
                })?(&context, &model, background, mode)?;
                registration.handler = handler.handler;
                if name == "workflow" {
                    registration.prepare = handler.prepare;
                }
                registry.register(registration);
            }
        }
        let weak = Arc::downgrade(&context);
        let prepare_result = result_cache.map(|cache| {
            Arc::new(move |result: &mut ToolResult| prepare_tool_result(result, cache.as_ref()))
                as PrepareResult
        });
        let executor = Arc::new(RegistryToolExecutor {
            registry,
            catalog: catalog.clone(),
            permission_policy,
            event_sink,
            hooks: self.hooks.clone(),
            diagnostics: self.diagnostics.clone(),
            cancellation_factory: self.cancellation_factory.clone(),
            mode,
            handler_context: Arc::new(WorkingDirectoryContext),
            bind_cancellation: Arc::new(move |cancellation| {
                if let Some(context) = weak.upgrade() {
                    context.lock().tool_cancel_scope = cancellation;
                }
            }),
            prepare_result,
            sandbox_workspace: None,
        });
        Ok(RunToolServices { catalog, executor })
    }

    pub fn into_factory(self) -> RunToolServicesFactory {
        Arc::new(
            move |context, model, interaction, background, file_delivery| {
                // ApplicationContainer seeds the collaborators required by the configured tool registry.
                self.create(context, model, interaction, background, file_delivery)
                    .expect("Invalid run tool composition")
            },
        )
    }
}
