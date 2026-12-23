//! Run-owned delegation, activity publication, archival and cancellation.
use crate::{
    application::agent::{
        context::{
            spawn_background, spawn_checkpoint, AgentContext, SaveSubagentRun, SharedContext,
        },
        loop_kernel::{LoopError, LoopResult},
        subagent_api::{resolve_subagent_task_model, SubagentDependencies},
        subagents::{
            control::SubagentControl,
            format::format_subagent_results,
            orchestrator::{OrchestratorConfig, SubagentOrchestrator},
            specs::build_subagent_task_specs,
            store::SubagentStoreFactory,
        },
    },
    core::{
        model_mapper::string_repr,
        models::{
            agent::{AgentMode, ModelSelection},
            agent_events::{
                AgentNotice, SubagentProgressEvent, SubagentRunArchiveCompleted,
                SubagentRunFinished, SubagentRunStarted,
            },
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            primitives::JsonMap,
            subagents::{SubagentResult, SubagentTask},
            tools::{ToolCall, ToolResult},
        },
        ports::{
            background::BackgroundManager,
            cancellation::{CancellationSourceFactory, SubagentControlPort},
            events::{CompositeEventSink, EventSink},
        },
    },
};
use chrono::Local;
use parking_lot::Mutex;
use serde_json::json;
use std::{
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Weak,
    },
};
use uuid::Uuid;

type Control = Arc<dyn SubagentControlPort>;
/// Optional per-owner run implementation. Production uses the native orchestrator.
pub type SubagentRunHandler = Arc<
    dyn Fn(
            Vec<SubagentTask>,
            Vec<Control>,
        ) -> futures::future::BoxFuture<'static, LoopResult<Vec<SubagentResult>>>
        + Send
        + Sync,
>;
type Checkpoint = tokio::sync::oneshot::Receiver<Result<(), String>>;
type Pending = Arc<Mutex<Option<ExternalWork>>>;
pub struct SubagentTool {
    pub run_handler: Option<SubagentRunHandler>,
    pub context: Weak<Mutex<AgentContext>>,
    pub model: ModelSelection,
    pub working_directory: PathBuf,
    pub event_sink: Arc<dyn EventSink>,
    pub save_run: Option<SaveSubagentRun>,
    pub cancellation_factory: Arc<dyn CancellationSourceFactory>,
    pub dependencies: SubagentDependencies,
    pub store_factory: Arc<dyn SubagentStoreFactory>,
    pub mode: AgentMode,
    pub max_concurrency: i64,
    pub background: bool,
    pub background_supervisor: Arc<dyn BackgroundManager>,
    _running_foreground: AtomicBool,
}
impl std::ops::Deref for SubagentTool {
    type Target = SubagentDependencies;
    fn deref(&self) -> &Self::Target {
        &self.dependencies
    }
}
impl SubagentTool {
    pub fn new(
        context: &SharedContext,
        model: ModelSelection,
        background: bool,
        mode: AgentMode,
        cancellation_factory: Arc<dyn CancellationSourceFactory>,
        dependencies: SubagentDependencies,
        store_factory: Arc<dyn SubagentStoreFactory>,
    ) -> Result<Arc<Self>, String> {
        let ctx = context.lock();
        Ok(Arc::new(Self {
            run_handler: None,
            context: Arc::downgrade(context),
            model,
            working_directory: ctx.working_dir.clone().into(),
            event_sink: Arc::new(CompositeEventSink::new(vec![
                ctx.subagent_activity.clone(),
                ctx.event_handler.clone(),
            ])),
            save_run: ctx.save_subagent_run.clone(),
            cancellation_factory,
            dependencies,
            store_factory,
            mode,
            max_concurrency: ctx.subagent_max_concurrency,
            background,
            background_supervisor: ctx
                .background_manager
                .clone()
                .ok_or("Subagent requires a run-owned background manager")?,
            _running_foreground: AtomicBool::new(false),
        }))
    }
    pub fn handler(self: &Arc<Self>) -> ToolHandler {
        let this = self.clone();
        ToolHandler::Async(Arc::new(move |call, _| {
            let this = this.clone();
            Box::pin(async move { this.execute(&call).await })
        }))
    }
    pub async fn execute(self: &Arc<Self>, call: &ToolCall) -> Result<ToolResult, String> {
        let context = self.context.upgrade().ok_or("Subagent context closed")?;
        let reject = |message: String| ToolResult {
            name: "subagent".into(),
            status: "error".into(),
            exit_code: 1,
            command: call.command.clone(),
            output: message,
            ..Default::default()
        };
        if context
            .lock()
            .background_tasks
            .values()
            .any(|(name, job)| name.starts_with("subagent-run-") && !job.is_finished())
            || self._running_foreground.swap(true, Ordering::AcqRel)
        {
            return Ok(reject("Agent mode allows only one active subagent".into()));
        }
        let _release = Release(&self._running_foreground);
        let presets = match self.preset_service.list() {
            Ok(items) => items.into_iter().map(|p| (p.name.clone(), p)).collect(),
            Err(e) => return Ok(reject(format!("Invalid subagent request: {e}"))),
        };
        let (tasks, summary) = match build_subagent_task_specs(
            &call.args,
            self.mode.value(),
            Some(&presets),
        )
        .and_then(|(tasks, summary)| {
            self.validate_task(&tasks[0], 1)?;
            Ok((tasks, summary))
        }) {
            Ok(pair) => pair,
            Err(e) => return Ok(reject(format!("Invalid subagent request: {e}"))),
        };
        let model_labels = tasks
            .iter()
            .map(|task| {
                let preset = task
                    .preset_snapshot
                    .as_ref()
                    .filter(|_| task.preset.as_deref().is_some_and(|s| !s.is_empty()));
                resolve_subagent_task_model(
                    task.model.as_deref(),
                    task.provider.as_deref(),
                    preset.and_then(|p| p.model.as_deref()),
                    Some(&task.role),
                    task.model_route.as_deref(),
                    &self.model.provider_id,
                    &self.model.model_id,
                    &self.routes,
                    &self.providers,
                    preset.and_then(|p| p.provider.as_deref()),
                )
                .1
            })
            .collect();
        let run_id = gen_run_id();
        let controls = tasks
            .iter()
            .enumerate()
            .map(|(i, task)| {
                let supervisor = self.background_supervisor.clone();
                let message = format!(
                    "[Subagent interrupted by user: {run_id}, worker {}]\nTask: {}",
                    i + 1,
                    task.label
                        .as_deref()
                        .filter(|s| !s.is_empty())
                        .unwrap_or(&task.prompt)
                );
                Arc::new(SubagentControl::new(
                    &*self.cancellation_factory,
                    Some(Arc::new(move || supervisor.record_interruption(&message))),
                )) as Control
            })
            .collect::<Vec<_>>();
        let started = SubagentRunStarted {
            run_id: run_id.clone(),
            tasks: tasks.clone(),
            model_labels,
            controls: controls.clone(),
            name: String::new(),
            phased: false,
            run_control: None,
        };
        let orchestrator = self
            .run_handler
            .is_none()
            .then(|| self.orchestrator(&run_id, controls.clone()));
        let mut run = Run {
            pending: None,
            tool: self.clone(),
            started,
            orchestrator,
            active: false,
            begun: false,
        };
        if !self.background {
            let results = run.run_and_emit().await.map_err(|e| e.to_string())?;
            return Ok(completed(call, &run_id, &results, &tasks, false));
        }
        let supervisor = self.background_supervisor.clone();
        supervisor.register_external_work();
        let pending = Arc::new(Mutex::new(Some(ExternalWork(Some(supervisor)))));
        run.pending = Some(pending.clone());
        let invocation = call.clone();
        let id = run_id.clone();
        let operation = async move {
            let result = run.run_and_emit().await;
            if controls.iter().any(|control| control.cancel_requested()) {
                return;
            }
            let Some(pending) = pending.lock().take() else {
                return;
            };
            match result {
                Err(LoopError::Cancelled) => {}
                Err(error) => pending.publish(ToolResult {
                    name: "subagent".into(),
                    status: "error".into(),
                    output: format!("[background subagents failed] {}", exception_text(&error)),
                    exit_code: 1,
                    command: invocation.command.clone(),
                    source_call_id: invocation.id.clone(),
                    result_kind: "subagent".into(),
                    ..Default::default()
                }),
                Ok(results) => pending.publish(completed(&invocation, &id, &results, &tasks, true)),
            }
        };
        spawn_background(&context, format!("subagent-run-{run_id}"), operation)
            .ok_or("Missing Tokio runtime")?;
        Ok(ToolResult {
            name: "subagent".into(),
            status: "ok".into(),
            command: call.command.clone(),
            result_kind: "subagent".into(),
            data: json!({"wait_for_background":true,"subagent_run_id":run_id})
                .as_object()
                .unwrap()
                .clone(),
            output: format!("Started subagent run {run_id} ({summary}) in background"),
            model_output: Some(format!("Started subagent run {run_id} in background")),
            ..Default::default()
        })
    }
    pub fn validate_task(&self, task: &SubagentTask, index: usize) -> Result<(), String> {
        let provider = task.provider.as_deref().unwrap_or_default();
        let quoted_provider = task
            .provider
            .as_deref()
            .map(string_repr)
            .unwrap_or_else(|| "None".into());
        if let Some(model) = task
            .model
            .as_deref()
            .filter(|m| !m.is_empty() && *m != "default")
        {
            let selected = self
                .providers
                .get_provider(provider)
                .filter(|p| p.enabled)
                .ok_or_else(|| format!("task {index}: unavailable provider {quoted_provider}"))?;
            if !selected.models.iter().any(|m| m.model_id == model) {
                return Err(format!(
                    "task {index}: unknown model {} for provider {quoted_provider}",
                    string_repr(model)
                ));
            }
        }
        if let Some(preset) = task.preset.as_deref().filter(|s| !s.is_empty()) {
            let selected = task
                .preset_snapshot
                .as_ref()
                .filter(|s| s.base == task.role)
                .ok_or_else(|| {
                    format!(
                        "task {index}: invalid preset snapshot {}",
                        string_repr(preset)
                    )
                })?;
            if let Some(model) = selected.model.as_deref().filter(|m| {
                !m.is_empty()
                    && *m != "main"
                    && matches!(task.model.as_deref(), None | Some("" | "default"))
            }) {
                if let Some(provider) = selected.provider.as_deref().filter(|s| !s.is_empty()) {
                    if self
                        .providers
                        .get_provider(provider)
                        .is_none_or(|p| !p.enabled || !p.models.iter().any(|m| m.model_id == model))
                    {
                        return Err(format!(
                            "task {index}: unknown preset model {} for provider {}",
                            string_repr(model),
                            string_repr(provider)
                        ));
                    }
                } else if self.providers.resolve_model(model).is_none() {
                    return Err(format!(
                        "task {index}: unknown preset model {}",
                        string_repr(model)
                    ));
                }
            }
        }
        Ok(())
    }
    pub fn orchestrator(&self, run_id: &str, controls: Vec<Control>) -> Arc<SubagentOrchestrator> {
        let factory = self.cancellation_factory.clone();
        SubagentOrchestrator::new(OrchestratorConfig {
            model: self.model.clone(),
            working_dir: self.working_directory.to_string_lossy().into_owned(),
            event_sink: self.event_sink.clone(),
            run_id: run_id.to_owned(),
            controls,
            max_concurrency: self.max_concurrency,
            dependencies: self.dependencies.clone(),
            store_factory: self.store_factory.clone(),
            isolate: false,
            start_from: "latest".into(),
            aux_control_factory: Some(Arc::new(move || {
                Arc::new(SubagentControl::new(&*factory, None))
            })),
        })
    }
    pub async fn archive(&self, run_id: &str) -> Result<(), String> {
        self.archive_owned(run_id, None).await
    }
    async fn archive_owned(&self, run_id: &str, pending: Option<Pending>) -> Result<(), String> {
        let Some(ready) = self.begin_archive(run_id, pending) else {
            return Ok(());
        };
        ready.await.map_err(|e| e.to_string())?
    }
    fn begin_archive(&self, run_id: &str, pending: Option<Pending>) -> Option<Checkpoint> {
        let save = self.save_run.clone()?;
        let sink = self.event_sink.clone();
        let id = run_id.to_owned();
        let (completed, ready) = tokio::sync::oneshot::channel();
        let publish = async move {
            // Keep external-work registration live even if the caller is
            // cancelled while this archive write is in flight.
            let _pending = pending;
            let result = save(id.clone()).await;
            sink.emit(
                &SubagentRunArchiveCompleted {
                    run_id: id,
                    saved: result.is_ok(),
                    telegram: result.as_ref().ok().cloned().unwrap_or_default(),
                }
                .into(),
            );
            let result = result.map(|_| ()).map_err(|e| {
                sink.emit(
                    &AgentNotice {
                        code: "subagent.archive_failed".into(),
                        parameters: json!({"error":e}).as_object().unwrap().clone(),
                        level: "error".into(),
                        ..Default::default()
                    }
                    .into(),
                );
                e
            });
            let _ = completed.send(result);
        };
        if let Some(context) = self.context.upgrade() {
            spawn_checkpoint(&context, publish);
        } else if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(publish);
        }
        Some(ready)
    }
}
struct Release<'a>(&'a AtomicBool);
impl Drop for Release<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release)
    }
}
/// Balance registered external work on cancellation, including pre-poll aborts.
pub(super) struct ExternalWork(pub Option<Arc<dyn BackgroundManager>>);
impl ExternalWork {
    pub fn publish(mut self, result: ToolResult) {
        if let Some(owner) = self.0.take() {
            owner.publish_external_result(result)
        }
    }
}
impl Drop for ExternalWork {
    fn drop(&mut self) {
        if let Some(owner) = self.0.take() {
            owner.finish_external_work()
        }
    }
}
fn exception_text(error: &LoopError) -> String {
    match error {
        LoopError::Failed(s)
            if s.split_once(": ")
                .is_some_and(|(name, _)| name.ends_with("Error")) =>
        {
            s.to_owned()
        }
        LoopError::Failed(s) => format!("RuntimeError: {s}"),
        _ => error.to_string(),
    }
}
struct Run {
    tool: Arc<SubagentTool>,
    started: SubagentRunStarted,
    orchestrator: Option<Arc<SubagentOrchestrator>>,
    pending: Option<Pending>,
    active: bool,
    begun: bool,
}
impl Run {
    fn cancel(&self) {
        for control in &self.started.controls {
            control.request_cancel();
        }
    }
    fn finish(&mut self, status: &str, results: Vec<SubagentResult>) {
        self.active = false;
        self.tool.event_sink.emit(
            &SubagentRunFinished {
                run_id: self.started.run_id.clone(),
                results,
                status: status.into(),
                ..Default::default()
            }
            .into(),
        );
    }
    async fn run_and_emit(mut self) -> LoopResult<Vec<SubagentResult>> {
        self.begun = true;
        self.active = true;
        self.tool.event_sink.emit(&self.started.clone().into());
        let tasks = self.started.tasks.clone();
        let result = match &self.orchestrator {
            Some(orchestrator) => orchestrator.run(tasks).await,
            None => {
                let run = self
                    .tool
                    .run_handler
                    .as_ref()
                    .expect("Missing subagent runner");
                run(tasks, self.started.controls.clone()).await
            }
        };
        match &result {
            Ok(results) => self.finish("ok", results.clone()),
            Err(LoopError::Cancelled) => {
                self.cancel();
                self.finish("cancelled", vec![]);
            }
            Err(error) => {
                for index in 0..self.started.tasks.len() {
                    self.tool.event_sink.emit(
                        &SubagentProgressEvent {
                            run_id: self.started.run_id.clone(),
                            index: index as i64,
                            kind: "error".into(),
                            text: exception_text(error),
                            ..Default::default()
                        }
                        .into(),
                    );
                }
                self.finish("error", vec![]);
            }
        }
        self.tool
            .archive_owned(&self.started.run_id, self.pending.clone())
            .await?;
        result
    }
}
impl Drop for Run {
    fn drop(&mut self) {
        if !self.begun || self.active {
            self.cancel();
        }
        if self.active {
            self.finish("cancelled", vec![]);
            // Register synchronously before shutdown gathers checkpoints.
            let _ = self
                .tool
                .begin_archive(&self.started.run_id, self.pending.clone());
        }
    }
}
fn completed(
    call: &ToolCall,
    run_id: &str,
    results: &[SubagentResult],
    tasks: &[SubagentTask],
    background: bool,
) -> ToolResult {
    let failed = |r: &SubagentResult| r.error.as_ref().is_some_and(|s| !s.is_empty());
    let error = results.iter().any(failed);
    let count = results
        .iter()
        .filter(|r| r.status == "ok" && !failed(r))
        .count();
    let effects = results
        .iter()
        .filter(|r| r.worktree_path.is_none())
        .flat_map(|r| r.files_changed.iter())
        .map(|path| ResourceEffect {
            kind: "modify".into(),
            resource: path.clone(),
            metadata: json!({"resource_type":"filesystem"})
                .as_object()
                .unwrap()
                .clone(),
            ..Default::default()
        })
        .collect();
    ToolResult {
        name: "subagent".into(),
        status: if error { "error" } else { "ok" }.into(),
        output: format!(
            "Subagent run {run_id} finished: {count} done, {} failed\n\n{}",
            results.len() - count,
            format_subagent_results(results, Some(tasks))
        ),
        model_output: match results {
            [result] => Some(format!(
                "Run {run_id}: {}",
                crate::application::agent::subagents::format::model_report(
                    result,
                    call.args.get("model").and_then(serde_json::Value::as_str)
                )
            )),
            _ => None,
        },
        exit_code: i64::from(error),
        command: call.command.clone(),
        source_call_id: if background {
            call.id.clone()
        } else {
            String::new()
        },
        result_kind: "subagent".into(),
        effects,
        ..Default::default()
    }
}
pub fn gen_run_id() -> String {
    format!(
        "{}-{}",
        Local::now().format("%Y%m%d-%H%M%S"),
        &Uuid::new_v4().simple().to_string()[..6]
    )
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "tool".into(),
            facts: vec!["Delegates work to subagents".into()],
        },
        operation: "subagent".into(),
        parameters: call.args.clone(),
        ..Default::default()
    }
}
pub async fn execute_unbound_subagent(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires injected subagent collaborators",
        call.tool_name
    ))
}
pub fn _subagent_task_schema() -> JsonMap {
    serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "label": {
      "type": "string",
      "description": "Required short name for this task, not the whole run"
    },
    "role": {
      "type": "string",
      "minLength": 1,
      "description": "Built-in scout, implement, verify or a user role based on them from /agents"
    },
    "effort": {
      "type": "string",
      "enum": [
        "default",
        "low",
        "medium",
        "high",
        "xhigh",
        "max"
      ],
      "default": "default",
      "description": "Reasoning effort"
    },
    "prompt": {
      "type": "string"
    },
    "code": {
      "type": "boolean",
      "default": false,
      "description": "Scout only. True returns all source ranges and imports needed for implementation. False returns a detailed textual answer"
    },
    "acceptance": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "model": {
      "type": "string",
      "default": "default"
    },
    "provider": {
      "type": "string",
      "minLength": 1,
      "default": "default"
    }
  },
  "required": [
    "label",
    "prompt",
    "model",
    "provider"
  ],
  "additionalProperties": false,
  "oneOf": [
    {
      "properties": {
        "model": {
          "const": "default"
        },
        "provider": {
          "const": "default"
        }
      }
    },
    {
      "properties": {
        "model": {
          "not": {
            "const": "default"
          }
        },
        "provider": {
          "not": {
            "const": "default"
          }
        }
      }
    }
  ]
}"###).expect("Invalid built-in subagent schema")
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"subagent".into(),
description:"Delegate work to a subagent. Use concrete model and provider IDs together only when the user specifies them. Otherwise use the default route".into(),
input_schema:_subagent_task_schema(),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream",
  "background_capable": true,
  "delegation": true
}"###).expect("Invalid built-in policy"),
category:"agent".into(),
result_kind:"subagent".into(),
nonblank_arguments:vec!["label".into(),"prompt".into(),"acceptance".into(),"model".into()],..Default::default()};
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::Async(std::sync::Arc::new(|call, _| {
            Box::pin(async move { execute_unbound_subagent(&call).await })
        })),
        assess_permission,
    );
    tool.permission_required = false;
    tool.strict_schema = false;
    tool
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_mutations_outside_worktrees_flow_to_the_parent() {
        let results = vec![
            SubagentResult {
                files_changed: vec!["src/main.rs".into()],
                ..Default::default()
            },
            SubagentResult {
                task_index: 1,
                error: Some("wrong".into()),
                worktree_path: Some("/isolated".into()),
                files_changed: vec!["ignored.rs".into()],
                ..Default::default()
            },
        ];
        let tasks = vec![SubagentTask::default(); 2];
        let result = completed(&ToolCall::new("subagent"), "id", &results, &tasks, false);
        assert!(result
            .output
            .starts_with("Subagent run id finished: 1 done, 1 failed"));
        assert_eq!(result.status, "error");
        assert_eq!(result.effects.len(), 1);
        assert_eq!(result.effects[0].resource, "src/main.rs");
    }
}
