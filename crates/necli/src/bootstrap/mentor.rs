use super::subagents::{make_subagent_worker_resources, system_extension};
use crate::{
    application::{
        agent::{
            context::SharedContext,
            subagent_api::{PromptAssemblerFactory, WorkerOptions},
            subagents::{control::SubagentControl, scheduler::subagent_budgets},
        },
        prompts::builder::PromptBuilder,
        workspace_context::resolve_non_strict,
    },
    core::{
        model_mapper::value_text,
        ports::{
            background::BackgroundProcessControl, cancellation::CancellationSourceFactory,
            diagnostics::DiagnosticSink, events::NullEventSink, hooks::HookPort,
            model::ModelGateway, settings::SettingsPort,
        },
    },
    infrastructure::{
        subagents::progress::ProgressStoreFactory,
        tools::{runtime::catalog::ToolRegistry, shell::SUBAGENT_FOREGROUND_TIMEOUT_SECONDS},
    },
    interfaces::cli::commands::mentor::{
        _MentorRunner, CompressHistory, Mentor, MentorRunnerFactory, MentorSession,
    },
    resources::prompts::mentor::MENTOR_SYSTEM_PROMPT,
};
use chrono::Local;
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};
use uuid::Uuid;

#[derive(Clone)]
pub struct MentorFactoryConfig {
    pub registry: Arc<ToolRegistry>,
    pub settings: Arc<dyn SettingsPort>,
    pub hooks: Arc<dyn HookPort>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cancellation_factory: Arc<dyn CancellationSourceFactory>,
    pub background_process_control: Arc<dyn BackgroundProcessControl>,
    pub model_gateway: Arc<dyn ModelGateway>,
    pub prompt_assembler_factory: PromptAssemblerFactory,
    pub prompt_builder: Arc<PromptBuilder>,
    pub scratch_root: PathBuf,
}
pub type MentorSessionFactory = Arc<
    dyn Fn(Mentor, &str, CompressHistory, &SharedContext) -> Result<Arc<MentorSession>, String>
        + Send
        + Sync,
>;
pub fn make_mentor_session_factory(config: MentorFactoryConfig) -> MentorSessionFactory {
    let store_factory = ProgressStoreFactory::new(config.scratch_root);
    Arc::new(move |mentor, working_dir, compress_history, context| {
        let resolve = |path: &str| resolve_non_strict(Path::new(path)).map_err(|e| e.to_string());
        if resolve(working_dir)? != resolve(&context.lock().working_dir)? {
            return Err("Mentor working directory differs from the active agent context".into());
        }
        let (catalog, model_access, executor_factory) = make_subagent_worker_resources(
            context,
            config.registry.clone(),
            config.settings.clone(),
            config.hooks.clone(),
            config.diagnostics.clone(),
            config.background_process_control.clone(),
            config.model_gateway.clone(),
            Some(Arc::new(NullEventSink)),
        );
        let run_id = format!("mentor-{}", Uuid::new_v4().simple());
        let store = Arc::new(store_factory.call(&run_id)?);
        store.initialize(1).map_err(|e| e.to_string())?;
        let (max_context_tokens, max_wall_sec) = subagent_budgets(1);
        let create_runner: MentorRunnerFactory = {
            let executor_factory = executor_factory.clone();
            let prompt_assembler_factory = config.prompt_assembler_factory.clone();
            let prompt_builder = config.prompt_builder.clone();
            let diagnostics = config.diagnostics.clone();
            Arc::new(move |mentor, working_dir, control, event_sink| {
                let proof = format!(
                    "Working directory: {}\nToday's date: {}",
                    resolve(working_dir)?.display(),
                    Local::now().format("%a %b %d %H:%M:%S %Y")
                );
                _MentorRunner::new(
                    WorkerOptions {
                        index: 0,
                        prompt: String::new(),
                        provider_id: mentor.provider_id.clone(),
                        model_id: mentor.model_id.clone(),
                        proof,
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
                    },
                    MENTOR_SYSTEM_PROMPT,
                )
            })
        };
        let cancellation_factory = config.cancellation_factory.clone();
        let settings = config.settings.clone();
        Ok(MentorSession::new(
            mentor,
            working_dir.to_owned(),
            compress_history,
            create_runner,
            Arc::new(move || Arc::new(SubagentControl::new(cancellation_factory.as_ref(), None))),
            Arc::new(move || value_text(&settings.get("mentor_instructions", "".into()))),
            executor_factory,
        ))
    })
}
