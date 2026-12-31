use crate::{
    application::{
        agent::{
            context::SharedContext,
            loop_kernel::{LoopError, LoopResult},
            subagent_api::{_ApiSubagentRunner, ExecutorFactory, WorkerOptions, WorkerResponse},
            subagents::{control::SubagentControl, orchestrator::AuxControlFactory},
        },
        frontend::dependencies::FrontendServices,
        prompts::runtime_events::runtime_user_message,
        splitlines,
        workspace_context::resolve_non_strict,
    },
    core::{
        model_mapper::value_text,
        models::{
            effects::ResourceEffect, events::AgentEvent, primitives::JsonMap,
            provider_messages::SystemMessage, providers::ModelConfigurationView, tools::ToolCall,
        },
        ports::{
            cancellation::{CancellationSourceFactory, SubagentControlPort},
            events::EventSink,
            settings::SettingsPort,
        },
    },
    localization::{self, Localization},
    provider_usage::format_provider_usage,
    resources::prompts::mentor::{build_mentor_evaluation_prompt, MENTOR_SYSTEM_PROMPT},
};
use futures::future::{AbortHandle, Abortable, BoxFuture};
use parking_lot::Mutex;
use serde_json::json;
use std::{
    ops::Deref,
    path::Path,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Instant,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Mentor {
    pub provider_id: String,
    pub model_id: String,
    pub model_label: String,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MentorEvaluation {
    pub verdict: String,
    pub report: String,
}

/// Terminal bindings keep the buffer's control and presentation owned by the view.
pub trait MentorBuffer: Send + Sync {
    fn control(&self) -> Option<Arc<dyn SubagentControlPort>>;
    fn on_queued(&self);
    fn on_start(&self);
    fn on_chunk(&self, text: &str);
    fn on_iteration(&self, n: i64);
    fn on_usage(&self, usage_metadata: Option<&JsonMap>);
    fn tool_activity(&self, call: &ToolCall) -> (String, String);
    fn on_tool_start(&self, tool_name: &str, command: &str, args: &JsonMap, emoji: &str);
    fn on_tool_done(&self, elapsed: f64, error: bool, output: &str, effects: &[ResourceEffect]);
    fn on_done(&self, response: &str);
    fn on_error(&self, error: &str);
}
#[derive(Default)]
pub struct MentorEventSink {
    pub buffer: Mutex<Option<Arc<dyn MentorBuffer>>>,
}
impl MentorEventSink {
    pub fn new(buffer: Option<Arc<dyn MentorBuffer>>) -> Self {
        Self {
            buffer: Mutex::new(buffer),
        }
    }
}
impl EventSink for MentorEventSink {
    fn emit(&self, event: &AgentEvent) {
        let AgentEvent::SubagentProgressEvent(event) = event else {
            return;
        };
        let Some(buffer) = self.buffer.lock().clone() else {
            return;
        };
        match event.kind.as_str() {
            "queued" => buffer.on_queued(),
            "started" => buffer.on_start(),
            "chunk" => buffer.on_chunk(&event.text),
            "iteration" => buffer.on_iteration(event.iteration),
            "usage" => buffer.on_usage(event.usage.as_ref()),
            "tool_started" => {
                if let Some(call) = &event.call {
                    let (command, emoji) = buffer.tool_activity(call);
                    buffer.on_tool_start(&call.tool_name, &command, &call.args, &emoji);
                }
            }
            "tool_finished" => {
                if let Some(result) = &event.result {
                    buffer.on_tool_done(
                        event.elapsed,
                        result.status == "error",
                        &result.output,
                        &result.effects,
                    )
                }
            }
            "done" => buffer.on_done(&event.text),
            "error" => buffer.on_error(&event.text),
            _ => {}
        }
    }
}

pub struct _MentorRunner {
    pub worker: Arc<_ApiSubagentRunner>,
    pub _mentor_system_prompt: String,
    pub _session_started: AtomicBool,
}
impl Deref for _MentorRunner {
    type Target = _ApiSubagentRunner;
    fn deref(&self) -> &_ApiSubagentRunner {
        self.worker.as_ref()
    }
}
impl _MentorRunner {
    pub fn new(
        options: WorkerOptions,
        system_prompt: impl Into<String>,
    ) -> Result<Arc<Self>, String> {
        Ok(Arc::new(Self {
            worker: _ApiSubagentRunner::new(options)?,
            _mentor_system_prompt: system_prompt.into(),
            _session_started: false.into(),
        }))
    }
    pub fn _build_system_prompt(&self) -> &str {
        &self._mentor_system_prompt
    }
    pub async fn review(&self, prompt: &str) -> LoopResult<WorkerResponse> {
        {
            let mut state = self.state.lock();
            if !self._session_started.swap(true, Ordering::AcqRel) {
                state
                    .messages
                    .push(SystemMessage::new(self._build_system_prompt()).into());
            }
            state
                .messages
                .push(runtime_user_message("mentor_review_request", prompt)?.into());
            state.activity_start_time = Instant::now();
            state._last_input_tokens = 0;
        }
        self.worker._run_kernel(false).await
    }
    fn rebind(
        &self,
        event_sink: Arc<dyn EventSink>,
        control: Arc<dyn SubagentControlPort>,
        factory: &ExecutorFactory,
    ) -> Arc<Self> {
        let mut options = self.options.clone();
        options.event_sink = event_sink;
        options.control = control.clone();
        options.executor = factory(control, "verify", None);
        let worker = Arc::new(_ApiSubagentRunner {
            options,
            working_dir: self.working_dir.clone(),
            allowed_verify_cwds: self.allowed_verify_cwds.clone(),
            state: self.state.clone(),
        });
        Arc::new(Self {
            worker,
            _mentor_system_prompt: self._mentor_system_prompt.clone(),
            _session_started: self._session_started.load(Ordering::Acquire).into(),
        })
    }
}
pub type CompressHistory = Arc<
    dyn Fn(String, String) -> BoxFuture<'static, Result<(String, String), String>> + Send + Sync,
>;
pub type MentorSessionFactory = Arc<
    dyn Fn(Mentor, &str, CompressHistory, &SharedContext) -> Result<Arc<MentorSession>, String>
        + Send
        + Sync,
>;
pub type MentorRunnerFactory = Arc<
    dyn Fn(
            &Mentor,
            &str,
            Arc<dyn SubagentControlPort>,
            Arc<dyn EventSink>,
        ) -> Result<Arc<_MentorRunner>, String>
        + Send
        + Sync,
>;

pub fn make_mentor_session_factory<F>(
    settings: Arc<dyn SettingsPort>,
    cancellation_factory: Arc<dyn CancellationSourceFactory>,
    prepare: impl Fn(&SharedContext) -> Result<(ExecutorFactory, F), String> + Send + Sync + 'static,
) -> MentorSessionFactory
where
    F: Fn(
            &str,
            &str,
            &str,
            Arc<dyn SubagentControlPort>,
            Arc<dyn EventSink>,
        ) -> Result<WorkerOptions, String>
        + Send
        + Sync
        + 'static,
{
    let control: AuxControlFactory =
        Arc::new(move || Arc::new(SubagentControl::new(cancellation_factory.as_ref(), None)));
    Arc::new(move |mentor, working_dir, compress_history, context| {
        let resolve = |path: &str| resolve_non_strict(Path::new(path)).map_err(|e| e.to_string());
        if resolve(working_dir)? != resolve(&context.lock().working_dir)? {
            return Err("Mentor working directory differs from the active agent context".into());
        }
        let (executor, build) = prepare(context)?;
        Ok(MentorSession::new(
            mentor,
            working_dir.to_owned(),
            compress_history,
            Arc::new(move |mentor, directory, control, sink| {
                let options = build(
                    directory,
                    &mentor.provider_id,
                    &mentor.model_id,
                    control,
                    sink,
                )?;
                _MentorRunner::new(options, MENTOR_SYSTEM_PROMPT)
            }),
            control.clone(),
            settings.clone(),
            executor,
        ))
    })
}

pub struct MentorSessionState {
    pub _runner: Option<Arc<_MentorRunner>>,
    pub _review_count: i64,
    pub _event_sink: Arc<MentorEventSink>,
    pub _control: Arc<dyn SubagentControlPort>,
}
pub struct MentorSession {
    pub mentor: Mentor,
    pub working_dir: String,
    pub _compress_history: CompressHistory,
    pub _runner_factory: MentorRunnerFactory,
    pub _control_factory: AuxControlFactory,
    pub settings: Arc<dyn SettingsPort>,
    pub _executor_factory: ExecutorFactory,
    pub state: Mutex<MentorSessionState>,
}
struct Unbind(Arc<dyn SubagentControlPort>);
impl Drop for Unbind {
    fn drop(&mut self) {
        self.0.bind_task(None);
    }
}
impl MentorSession {
    pub fn new(
        mentor: Mentor,
        working_dir: String,
        compress_history: CompressHistory,
        runner_factory: MentorRunnerFactory,
        control_factory: AuxControlFactory,
        settings: Arc<dyn SettingsPort>,
        executor_factory: ExecutorFactory,
    ) -> Arc<Self> {
        let state = Mutex::new(MentorSessionState {
            _runner: None,
            _review_count: 0,
            _event_sink: Arc::default(),
            _control: control_factory(),
        });
        Arc::new(Self {
            mentor,
            working_dir,
            _compress_history: compress_history,
            _runner_factory: runner_factory,
            _control_factory: control_factory,
            settings,
            _executor_factory: executor_factory,
            state,
        })
    }
    pub async fn review(
        &self,
        task: &str,
        assistant_result: &str,
        changed_files: &str,
        buffer: Option<Arc<dyn MentorBuffer>>,
    ) -> LoopResult<MentorEvaluation> {
        let (previous, count, sink, control) = {
            let mut s = self.state.lock();
            s._review_count += 1;
            *s._event_sink.buffer.lock() = buffer.clone();
            s._control = match buffer {
                Some(buffer) => buffer
                    .control()
                    .ok_or("Mentor view is missing an injected cancellation control")?,
                None => (self._control_factory)(),
            };
            if s._control.cancel_requested() {
                return Err("Mentor review cannot reuse a cancelled control".into());
            }
            (
                s._runner.clone(),
                s._review_count,
                s._event_sink.clone(),
                s._control.clone(),
            )
        };
        let recheck = previous.is_some();
        let runner = if let Some(previous) = previous {
            if count > 1 {
                self._compress().await?
            }
            previous.rebind(sink, control.clone(), &self._executor_factory)
        } else {
            self._build_runner()?
        };
        let prompt = build_mentor_evaluation_prompt(
            task,
            assistant_result,
            changed_files,
            &value_text(&self.settings.get("mentor_instructions", "".into())),
            recheck,
        );
        {
            let mut s = self.state.lock();
            if !Arc::ptr_eq(&s._control, &control) {
                return Err(LoopError::Cancelled);
            }
            s._runner = Some(runner.clone());
        }
        let (abort, registration) = AbortHandle::new_pair();
        let callback: Box<dyn Fn() + Send + Sync> = Box::new(move || abort.abort());
        control.bind_task(Some(Arc::new(callback)));
        let guard = Unbind(control.clone());
        if control.cancel_requested() {
            return Err(LoopError::Cancelled);
        }
        let (text, _, error) = Abortable::new(runner.review(&prompt), registration)
            .await
            .map_err(|_| LoopError::Cancelled)??;
        drop(guard);
        if let Some(error) = error {
            return Err(error.into());
        }
        Ok(_parse_verdict(
            text.trim(),
            &Localization::new(self.settings.as_ref()).get_lang(),
        )?)
    }
    pub fn cancel_active_review(&self) {
        let control = {
            let s = self.state.lock();
            s._runner.as_ref().map(|_| s._control.clone())
        };
        if let Some(control) = control {
            control.request_cancel();
        }
    }
    pub fn reset(&self) {
        *self.state.lock() = MentorSessionState {
            _runner: None,
            _review_count: 0,
            _event_sink: Arc::default(),
            _control: (self._control_factory)(),
        };
    }
    pub async fn _compress(&self) -> LoopResult<()> {
        let Some(runner) = self.state.lock()._runner.clone() else {
            return Ok(());
        };
        let history = runner
            .state
            .lock()
            .messages
            .iter()
            .map(|message| {
                let role = match message.role.as_str() {
                    "user" => "HumanMessage",
                    "assistant" => "AIMessage",
                    "system" => "SystemMessage",
                    "tool" => "ToolMessage",
                    _ => "BaseMessage",
                };
                format!("{role}: {}", value_text(&message.content))
            })
            .collect::<Vec<_>>()
            .join("\n\n");
        if history.trim().is_empty() {
            return Ok(());
        }
        let (compressed, _model) = (self._compress_history)(history, "compress".into()).await?;
        let compressed = compressed.trim();
        if compressed.is_empty() {
            return Ok(());
        }
        runner.state.lock().messages = vec![SystemMessage::new(format!(
            "{}\n\n[Compressed mentor context]\n{compressed}",
            runner._build_system_prompt()
        ))
        .into()];
        Ok(())
    }
    pub fn _build_runner(&self) -> Result<Arc<_MentorRunner>, String> {
        let (control, sink) = {
            let s = self.state.lock();
            (s._control.clone(), s._event_sink.clone())
        };
        (self._runner_factory)(&self.mentor, &self.working_dir, control, sink)
    }
}
pub fn _parse_verdict(report: &str, language: &str) -> Result<MentorEvaluation, String> {
    let first = splitlines(report)
        .into_iter()
        .next()
        .unwrap_or("")
        .trim()
        .to_uppercase();
    if let Some(verdict @ ("PASS" | "FAIL")) = first.strip_prefix("VERDICT: ") {
        return Ok(MentorEvaluation {
            verdict: verdict.into(),
            report: report.into(),
        });
    }
    let invalid = localization::t("mentor.invalid_verdict", language, &JsonMap::new())?;
    Ok(MentorEvaluation {
        verdict: "FAIL".into(),
        report: format!("VERDICT: FAIL\n\n{invalid}\n\n{report}")
            .trim_end()
            .to_owned(),
    })
}

pub trait MentorMenu: Send + Sync {
    fn translate(&self, key: &str) -> String;
    fn separator(&self) -> String;
    fn settings_menu(
        &self,
        title: String,
        subtitle: String,
        items: Vec<JsonMap>,
    ) -> BoxFuture<'_, Result<Option<usize>, String>>;
    fn select_api_model_menu(
        &self,
        api_models: Vec<ModelConfigurationView>,
        current_id: String,
        current_provider_id: String,
        group_labels: Vec<String>,
        title: String,
        catalog: bool,
    ) -> BoxFuture<'_, Result<Option<usize>, String>>;
}
/// The public picker returns aligned model, provider ID and display label lists.
type ModelChoices = (Vec<ModelConfigurationView>, Vec<String>, Vec<String>);

pub fn _available_models<R, M, L>(
    services: &FrontendServices<R, M, L>,
    ui: &dyn MentorMenu,
) -> Result<ModelChoices, String> {
    let service = &services.providers;
    let active = value_text(&services.settings.get("active_api", "".into()));
    let views = service.list_providers();
    let mut ordered = Vec::new();
    if !active.is_empty() {
        if let Some(provider) = service.get_provider(&active) {
            ordered.push(provider)
        }
    }
    ordered.extend(
        views
            .into_iter()
            .filter(|v| v.descriptor.id != active && v.enabled),
    );
    let mut models = Vec::new();
    let mut providers = Vec::new();
    let mut labels = Vec::new();
    for provider in ordered {
        let mut label = provider.descriptor.name;
        if provider.descriptor.capabilities.usage_reporting {
            let usage = service.usage(&provider.descriptor.id);
            label.push_str(&ui.separator());
            label.push_str(&format_provider_usage(Some(&usage.values))?);
        }
        for model in provider.models {
            models.push(model);
            providers.push(provider.descriptor.id.clone());
            labels.push(label.clone());
        }
    }
    Ok((models, providers, labels))
}
pub fn _resolve_saved_model<R, M, L>(
    services: &FrontendServices<R, M, L>,
) -> Option<(String, String, String)> {
    let provider_id = value_text(&services.settings.get("mentor_provider", "".into()));
    let model_id = value_text(&services.settings.get("mentor_model", "".into()));
    if provider_id.is_empty() || model_id.is_empty() {
        return None;
    }
    let provider = services
        .providers
        .get_provider(&provider_id)
        .filter(|p| p.enabled)?;
    let model = provider.models.iter().find(|m| m.model_id == model_id)?;
    Some((
        provider_id,
        model_id,
        format!("{} / {}", provider.descriptor.name, model.display_name),
    ))
}
pub async fn mentor_menu(
    enabled: bool,
    model_label: &str,
    rounds: i64,
    ui: &dyn MentorMenu,
) -> Result<Option<usize>, String> {
    let t = |key| ui.translate(key);
    let value = t(if enabled {
        "mentor.auto_on"
    } else {
        "mentor.auto_off"
    });
    let items = json!([
        {"label":t("mentor.auto_review"),"value":value},
        {"label":t("mentor.model_title"),"value":model_label},
        {"label":t("mentor.rounds"),"value":rounds.to_string()},
        {"label":t("mentor.instructions_edit"),"value":"›"},
        {"label":t("mentor.clear"),"value":"","role":"error","divider_before":true}
    ]);
    ui.settings_menu(
        t("mentor.title"),
        t("mentor.subtitle"),
        items
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_object().unwrap().clone())
            .collect(),
    )
    .await
}
pub async fn configure_mentor<R, M, L>(
    services: &FrontendServices<R, M, L>,
    ui: &dyn MentorMenu,
) -> Result<Option<Mentor>, String> {
    let saved = _resolve_saved_model(services);
    let (models, providers, labels) = _available_models(services, ui)?;
    if models.is_empty() {
        return Ok(None);
    }
    let (current_provider_id, current_id, _) = saved.unwrap_or_default();
    let Some(choice) = ui
        .select_api_model_menu(
            models.clone(),
            current_id,
            current_provider_id,
            labels,
            ui.translate("mentor.model_title"),
            true,
        )
        .await?
    else {
        return Ok(None);
    };
    let model = models.get(choice).ok_or("Missing mentor model")?;
    let provider_id = providers[choice].clone();
    let model_id = model.model_id.clone();
    let model_label = format!(
        "{} / {}",
        services
            .providers
            .get_provider(&provider_id)
            .ok_or("Missing mentor provider")?
            .descriptor
            .name,
        model.display_name
    );
    services.settings.set_values(
        json!({"mentor_provider":provider_id,"mentor_model":model_id})
            .as_object()
            .unwrap()
            .clone(),
    )?;
    Ok(Some(Mentor {
        provider_id,
        model_id,
        model_label,
    }))
}
