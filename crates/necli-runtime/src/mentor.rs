use crate::{
    application::{
        agent::{
            context::SharedContext,
            subagent_api::{ExecutorFactory, PromptAssemblerFactory, WorkerOptions},
            subagents::scheduler::subagent_budgets,
        },
        prompts::builder::PromptBuilder,
        workspace_context::resolve_non_strict,
    },
    composition::RuntimeComposition,
    core::ports::{
        background::BackgroundProcessControl, cancellation::SubagentControlPort,
        diagnostics::DiagnosticSink, events::EventSink, hooks::HookPort, model::ModelGateway,
        settings::SettingsPort,
    },
    infrastructure::subagents::progress::ProgressStoreFactory,
    subagents::{make_subagent_worker_resources, system_extension},
};
use chrono::Local;
use necli_tools::tools::{
    runtime::catalog::ToolRegistry, shell::SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};
use uuid::Uuid;

pub struct MentorWorkers {
    pub registry: Arc<ToolRegistry>,
    pub settings: Arc<dyn SettingsPort>,
    pub hooks: Arc<dyn HookPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub background_process_control: Arc<dyn BackgroundProcessControl>,
    pub model_gateway: Arc<dyn ModelGateway>,
    pub prompt_assembler_factory: PromptAssemblerFactory,
    pub prompt_builder: Arc<PromptBuilder>,
    pub scratch_root: PathBuf,
}

impl From<&RuntimeComposition> for MentorWorkers {
    fn from(c: &RuntimeComposition) -> Self {
        Self {
            registry: c.registry.clone(),
            settings: c.settings.clone(),
            hooks: c.container.hooks.clone(),
            diagnostics: c.container.runtime.diagnostics.clone(),
            background_process_control: c.background.clone(),
            model_gateway: c.provider_gateway.clone(),
            prompt_assembler_factory: c.container.prompt_assembler_factory.clone(),
            prompt_builder: c.container.prompt_builder.clone(),
            scratch_root: c.scratch_root.clone(),
        }
    }
}

pub type BuildWorker = Box<
    dyn Fn(
            &str,
            &str,
            &str,
            Arc<dyn SubagentControlPort>,
            Arc<dyn EventSink>,
        ) -> Result<WorkerOptions, String>
        + Send
        + Sync,
>;

impl MentorWorkers {
    pub fn factory(
        self,
    ) -> impl Fn(&SharedContext) -> Result<(ExecutorFactory, BuildWorker), String> + Send + Sync
    {
        let store_factory = ProgressStoreFactory::new(self.scratch_root);
        move |context| {
            let (catalog, model_access, executor_factory) = make_subagent_worker_resources(
                context,
                self.registry.clone(),
                self.settings.clone(),
                self.hooks.clone(),
                self.diagnostics.clone(),
                self.background_process_control.clone(),
                self.model_gateway.clone(),
                None,
            );
            let run_id = format!("mentor-{}", Uuid::new_v4().simple());
            let store = Arc::new(store_factory.call(&run_id)?);
            store.initialize(1).map_err(|e| e.to_string())?;
            let (max_context_tokens, max_wall_sec) = subagent_budgets(1);
            let build: BuildWorker = {
                let executor_factory = executor_factory.clone();
                let prompt_assembler_factory = self.prompt_assembler_factory.clone();
                let prompt_builder = self.prompt_builder.clone();
                let diagnostics = self.diagnostics.clone();
                Box::new(
                    move |working_dir, provider_id, model_id, control, event_sink| {
                        let root = resolve_non_strict(Path::new(working_dir))
                            .map_err(|e| e.to_string())?;
                        Ok(WorkerOptions {
                            index: 0,
                            prompt: String::new(),
                            provider_id: provider_id.into(),
                            model_id: model_id.into(),
                            proof: format!(
                                "Working directory: {}\nToday's date: {}",
                                root.display(),
                                Local::now().format("%a %b %d %H:%M:%S %Y")
                            ),
                            event_sink,
                            run_id: run_id.clone(),
                            control: control.clone(),
                            lease: None,
                            role: "verify".into(),
                            project_root: working_dir.into(),
                            model_access: model_access.clone(),
                            prompt_assembler: prompt_assembler_factory(),
                            prompt_builder: prompt_builder.clone(),
                            build_system_extension: Arc::new(system_extension),
                            catalog: catalog.clone(),
                            executor: executor_factory(control, "verify", None),
                            store: store.clone(),
                            foreground_timeout_seconds: SUBAGENT_FOREGROUND_TIMEOUT_SECONDS,
                            diagnostics: diagnostics.clone(),
                            dep_context: String::new(),
                            brief: String::new(),
                            goal_items: vec![],
                            preset: None,
                            allowed_verify_cwds: vec![],
                            max_context_tokens,
                            max_wall_sec,
                            effort: "default".into(),
                            code: false,
                            first_response: None,
                            schema: None,
                        })
                    },
                )
            };
            Ok((executor_factory, build))
        }
    }
}
