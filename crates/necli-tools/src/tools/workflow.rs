//! Run-owned delegation for approved external workflow scripts.
use super::{
    runtime::{
        arg_validation::validate_and_normalize,
        catalog::{Prepare, RegisteredTool, ToolHandler},
    },
    subagent::{ExternalWork, SubagentTool, TOOL as SUBAGENT},
    workflow_process::run_native,
};
use crate::{
    application::agent::{
        context::spawn_background,
        loop_kernel::{LoopError, LoopResult},
        subagents::{
            control::SubagentControl, orchestrator::SubagentOrchestrator,
            scheduler::subagent_budgets, specs::build_subagent_task, store::SubagentStore,
            structured_output::response_validator,
        },
    },
    core::{
        model_mapper::{json_dumps, value_text},
        models::{
            agent_events::{SubagentRunFinished, SubagentRunStarted, WorkflowPhaseChanged},
            effects::ResourceEffect,
            mode::AgentMode,
            permission::{PermissionRequest, RiskAssessment},
            primitives::JsonMap,
            subagents::SubagentResult,
            tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
        },
        ports::cancellation::SubagentControlPort,
    },
    infrastructure::persistence::workflows::{
        SharedWorkflowStore, WorkflowRepository, WorkflowRunStore, WorkflowSource,
    },
};
use futures::future::{AbortHandle, Abortable};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    path::Path,
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::time::{timeout_at, Instant};
use uuid::Uuid;

static WORKFLOW_TASK: LazyLock<ToolDescriptor> = LazyLock::new(|| {
    let mut task = SUBAGENT.descriptor.clone();
    task.input_schema["properties"]["schema"] = json!({"type":["object","boolean"]});
    task
});
const TIMEOUT: &str = "Workflow run exceeded its wall-clock limit";

/// Validate requests and own all worker, phase, dependency and publication state.
pub struct WorkflowRun {
    pub workers: Arc<SubagentTool>,
    pub run_id: String,
    pub store: Arc<SharedWorkflowStore>,
    pub orchestrator: Arc<SubagentOrchestrator>,
    pub control: Arc<dyn SubagentControlPort>,
    pub deadline: Instant,
    pub settings: Option<(bool, String)>,
    pub phase: Option<(String, String)>,
    pub phase_count: i64,
    pub indexes: HashMap<String, usize>,
    pub publish: Vec<usize>,
    pub summary: Value,
    pub error: Option<String>,
    pub finished: bool,
}
impl WorkflowRun {
    pub fn new(
        workers: Arc<SubagentTool>,
        store: Arc<SharedWorkflowStore>,
        run_id: String,
        control: Arc<dyn SubagentControlPort>,
        timeout: f64,
    ) -> Self {
        Self {
            orchestrator: workers.orchestrator(&run_id, vec![]),
            workers,
            store,
            run_id,
            control,
            deadline: Instant::now() + Duration::from_secs_f64(timeout.max(0.)),
            settings: None,
            phase: None,
            phase_count: 0,
            indexes: HashMap::new(),
            publish: vec![],
            summary: Value::Null,
            error: None,
            finished: false,
        }
    }

    fn _references(
        &self,
        ids: &Value,
        earlier: bool,
        workspace: bool,
    ) -> Result<Vec<usize>, String> {
        let invalid = "Expected distinct workflow task results";
        let ids = ids.as_array().ok_or(invalid)?;
        let mut unique = HashSet::new();
        if !ids
            .iter()
            .all(|id| id.as_str().is_some_and(|s| unique.insert(s)))
        {
            return Err(invalid.into());
        }
        if workspace && !ids.is_empty() && !self.settings.as_ref().is_some_and(|s| s.0) {
            return Err("Workspace inheritance and publication require isolate=True".into());
        }
        let store = self.store.0.lock();
        let mut indexes = vec![];
        for id in ids {
            let dependency = "Dependency must reference a completed task from this run";
            let index = *self.indexes.get(id.as_str().unwrap()).ok_or(dependency)?;
            let result = store.results.get(&(index as i64)).ok_or(dependency)?;
            let task = &store.tasks[&(index as i64)].1;
            if earlier && task.phase_index >= self.phase_count {
                return Err("Dependency must reference a task in an earlier phase".into());
            }
            if workspace
                && (task.role != "implement"
                    || result.status != "ok"
                    || result.commit_sha.as_deref().is_none_or(str::is_empty))
            {
                return Err("Workspace inheritance and publication require a successful isolated implementation".into());
            }
            if workspace && !earlier && (!result.has_changes || result.commits_count <= 0) {
                return Err("Publication requires an implementation with committed changes".into());
            }
            indexes.push(index);
        }
        Ok(indexes)
    }

    async fn _tasks(&mut self, payload: &Value) -> Result<Value, String> {
        let Some((name, brief)) = self
            .phase
            .as_ref()
            .filter(|_| payload["phase"].as_i64() == Some(self.phase_count))
        else {
            return Err("Tasks can only run inside their active phase".into());
        };
        let requests = payload["tasks"]
            .as_array()
            .ok_or("Expected a list of workflow tasks")?;
        let offset = {
            let store = self.store.0.lock();
            if store.tasks.len() + requests.len() > 500 {
                return Err("Workflow supports at most 500 tasks per run".into());
            }

            let phase_tasks = store
                .tasks
                .values()
                .rev()
                .take_while(|(_, task, _)| task.phase_index == self.phase_count)
                .count();
            if phase_tasks + requests.len() > 100 {
                return Err("Workflow supports at most 100 tasks per phase".into());
            }

            store.tasks.len()
        };
        if requests.is_empty() {
            return Ok(json!([]));
        }
        let presets = self
            .workers
            .preset_service
            .list()?
            .into_iter()
            .map(|p| (p.name.clone(), p))
            .collect();
        let mut specs = vec![];
        let mut workspace_from = HashMap::new();
        let mut records = vec![];
        for (i, item) in requests.iter().enumerate() {
            let index = offset + i;
            let number = index + 1;
            let args = item["task"]
                .as_object()
                .ok_or("Invalid workflow task request")?;
            let (raw, error) = validate_and_normalize("workflow task", args, Some(&WORKFLOW_TASK));
            if let Some(error) = error {
                return Err(error);
            }
            let mut task = build_subagent_task(
                &raw,
                &format!("task {number}"),
                name,
                self.phase_count,
                brief,
                Some(&presets),
            )?;
            task.schema = raw.get("schema").filter(|s| !s.is_null()).cloned();
            if let Some(schema) = &task.schema {
                if task.code {
                    return Err(format!(
                        "task {number}: schema cannot be combined with code=True"
                    ));
                }
                response_validator(schema)
                    .map_err(|e| format!("task {number}: invalid response schema: {e}"))?;
            }
            self.workers.validate_task(&task, number)?;
            let dependencies = self._references(&item["depends_on"], true, false)?;
            task.depends_on = dependencies.iter().map(|n| (*n + 1) as i64).collect();
            let sources = self._references(&item["workspace_from"], true, true)?;
            if task.role == "verify" && self.settings.as_ref().is_some_and(|s| s.0) {
                let store = self.store.0.lock();
                let implementations = dependencies
                    .into_iter()
                    .filter(|n| store.tasks[&(*n as i64)].1.role == "implement")
                    .collect::<HashSet<_>>();
                if implementations != sources.iter().copied().collect() {
                    return Err(format!("task {number}: isolated verify must reference the same implementations in depends_on and workspace_from"));
                }
            }
            workspace_from.insert(index, sources);
            specs.push(task);
            records.push(JsonMap::from_iter([
                ("depends_on".into(), item["depends_on"].clone()),
                ("workspace_from".into(), item["workspace_from"].clone()),
            ]));
        }
        let (previous_tasks, previous_results) = {
            let mut store = self.store.0.lock();
            let previous_tasks = store.tasks.values().map(|r| r.1.clone()).collect();
            let previous_results = store
                .results
                .iter()
                .map(|(i, r)| (*i as usize, r.clone()))
                .collect();
            for (i, (task, record)) in specs.iter().zip(records).enumerate() {
                let id = format!("task-{}", Uuid::new_v4().simple());
                self.indexes.insert(id.clone(), offset + i);
                store.append_task((offset + i) as i64, &id, task.clone(), record);
            }
            (previous_tasks, previous_results)
        };
        let controls = specs
            .iter()
            .map(|_| {
                Arc::new(SubagentControl::new(
                    &*self.workers.cancellation_factory,
                    None,
                )) as Arc<dyn SubagentControlPort>
            })
            .collect();
        let results = self
            .orchestrator
            .execute_phase(
                specs,
                controls,
                previous_tasks,
                previous_results,
                workspace_from,
            )
            .await
            .map_err(|e| e.to_string())?;
        let store = self.store.0.lock();
        results
            .iter()
            .map(|r| store.result_payload(r).map(Value::Object))
            .collect::<Result<Vec<_>, _>>()
            .map(Value::Array)
    }

    pub fn check_deadline(&self) -> LoopResult<()> {
        check_deadline(&*self.control, self.deadline)
    }
    pub async fn dispatch(&mut self, request: Value) -> Result<Value, String> {
        self.check_deadline().map_err(|e| e.to_string())?;
        if !request.is_object() || self.finished {
            return Err("Invalid request or workflow already finished".into());
        }
        match request["op"].as_str() {
            Some("configure") => {
                if self.settings.is_some() || self.phase_count > 0 {
                    return Err("Configure the workflow before its first phase".into());
                }
                let isolate = request["isolate"].as_bool();
                let start = request.get("start_from");
                let from = start.map_or(Some("latest"), Value::as_str);
                if isolate.is_none()
                    || !matches!(from, Some("latest" | "working"))
                    || (isolate == Some(false) && start.is_some())
                {
                    return Err(
                        "start_from must be latest or working and requires isolate=True".into(),
                    );
                }
                let (isolate, start_from) = (isolate.unwrap(), from.unwrap());
                self.orchestrator
                    .open(self.store.clone(), isolate, start_from)
                    .await
                    .map_err(|e| e.to_string())?;
                self.settings = Some((isolate, start_from.into()));
            }
            Some("begin") => {
                if self.phase.is_some() {
                    return Err("Close the current phase before starting another".into());
                }
                let values = request["name"]
                    .as_str()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .zip(request["brief"].as_str());
                let Some((name, brief)) = values.filter(|_| self.settings.is_some()) else {
                    return Err("A phase requires a name and an optional string brief".into());
                };
                self.phase_count += 1;
                self.phase = Some((name.into(), brief.into()));
                self.emit_phase(name, true);
                return Ok(json!(self.phase_count));
            }
            Some("end") => {
                if self.phase.is_none() || request["phase"].as_i64() != Some(self.phase_count) {
                    return Err("No matching active phase to close".into());
                }
                let (name, _) = self.phase.take().unwrap();
                self.emit_phase(&name, false);
            }
            Some("tasks") => return self._tasks(&request).await,
            Some("finish") => {
                if self.phase.is_some() || self.phase_count == 0 {
                    return Err("Workflow must finish at least one named phase".into());
                }
                self.publish = self._references(&request["publish"], false, true)?;
                self.summary = request["summary"].clone();
                self.finished = true;
            }
            Some("failed") => {
                let message: String = value_text(&request["message"]).chars().take(4000).collect();
                self.error = Some(if message.is_empty() {
                    "Workflow failed".into()
                } else {
                    message
                });
                self.finished = true;
            }
            _ => return Err("Unknown workflow request".into()),
        }
        Ok(Value::Null)
    }
    fn emit_phase(&self, name: &str, active: bool) {
        self.workers.event_sink.emit(
            &WorkflowPhaseChanged {
                run_id: self.run_id.clone(),
                index: self.phase_count,
                name: name.into(),
                active,
            }
            .into(),
        );
    }
    pub async fn finalize(&self) -> LoopResult<()> {
        self.check_deadline()?;
        if let Some(error) = &self.error {
            return Err(error.clone().into());
        }
        if !self.finished {
            return Err("Native workflow exited without returning from its entry point".into());
        }
        if !self.publish.is_empty() {
            let (tasks, results): (Vec<_>, Vec<_>) = {
                let store = self.store.0.lock();
                self.publish
                    .iter()
                    .map(|i| {
                        (
                            store.tasks[&(*i as i64)].1.clone(),
                            store.results[&(*i as i64)].clone(),
                        )
                    })
                    .unzip()
            };
            let control = self.control.clone();
            let deadline = self.deadline;
            let outcome = self
                .orchestrator
                .finalize(
                    &tasks,
                    &results,
                    Arc::new(move || check_deadline(&*control, deadline)),
                )
                .await?;
            if !outcome.starts_with("merge: ok") {
                return Err(outcome.into());
            }
        }
        Ok(())
    }
}
fn check_deadline(control: &dyn SubagentControlPort, deadline: Instant) -> LoopResult<()> {
    if control.cancel_requested() {
        return Err(LoopError::Cancelled);
    }
    if Instant::now() >= deadline {
        return Err(TIMEOUT.into());
    }
    Ok(())
}

/// Run or schedule one script with the turn's own delegation services.
pub struct WorkflowTool {
    pub workers: Arc<SubagentTool>,
    pub repository: WorkflowRepository,
    pub timeout: Option<f64>,
}
impl WorkflowTool {
    pub fn new(workers: Arc<SubagentTool>, repository: WorkflowRepository) -> Arc<Self> {
        Arc::new(Self {
            workers,
            repository,
            timeout: None,
        })
    }
    pub fn prepare(
        &self,
        call: &ToolCall,
        working_directory: &Path,
    ) -> Result<WorkflowSource, String> {
        let reference = call
            .args
            .get("workflow")
            .and_then(Value::as_str)
            .ok_or("workflow")?;
        self.repository.read(reference, working_directory)
    }
    pub fn preparer(self: &Arc<Self>) -> Prepare {
        let this = self.clone();
        Arc::new(move |call, dir| Ok(Arc::new(this.prepare(call, dir)?)))
    }
    pub fn handler(self: &Arc<Self>) -> ToolHandler {
        let this = self.clone();
        ToolHandler::Async(Arc::new(move |call, prepared| {
            let this = this.clone();
            Box::pin(async move {
                let source = prepared
                    .and_then(|p| p.downcast::<WorkflowSource>().ok())
                    .ok_or("Workflow requires an approved source snapshot")?;
                this.execute(&call, source).await
            })
        }))
    }
    pub async fn execute(
        self: &Arc<Self>,
        call: &ToolCall,
        prepared: Arc<WorkflowSource>,
    ) -> Result<ToolResult, String> {
        let (workflow_id, generation) = self.repository.register(&prepared)?;
        let run_id = format!("run-{}", Uuid::new_v4().simple());
        if !self.workers.background {
            return self
                ._run(call, prepared, &workflow_id, &run_id, &generation)
                .await;
        }
        let context = self
            .workers
            .context
            .upgrade()
            .ok_or("Workflow context closed")?;
        let supervisor = self.workers.background_supervisor.clone();
        supervisor.register_external_work();
        let pending = ExternalWork(Some(supervisor));
        let invocation = call.clone();
        let this = self.clone();
        let (id, run) = (workflow_id.clone(), run_id.clone());
        let deliver = async move {
            let mut result = match this
                ._run(&invocation, prepared, &id, &run, &generation)
                .await
            {
                Ok(result) => result,
                Err(failure) => {
                    this.workers.diagnostics.record(
                        "error",
                        "workflow.run_failed",
                        "Workflow execution failed",
                        json!({"error":failure}).as_object().unwrap(),
                    );
                    ToolResult {
                        name: "workflow".into(),
                        status: "error".into(),
                        command: invocation.command.clone(),
                        exit_code: 1,
                        output: format!("Workflow {id} ({run}) failed: {failure}"),
                        model_output: Some(format!("Run {run} failed: {failure}")),
                        result_kind: "workflow".into(),
                        ..Default::default()
                    }
                }
            };
            result.source_call_id = invocation.id.clone();
            pending.publish(result);
        };
        spawn_background(&context, format!("subagent-run-{run_id}"), deliver)
            .ok_or("Missing Tokio runtime")?;
        Ok(ToolResult {
            name: "workflow".into(),
            status: "ok".into(),
            command: call.command.clone(),
            result_kind: "workflow".into(),
            output: format!("Started workflow {workflow_id} ({run_id}) in background"),
            model_output: (call.args.get("workflow").and_then(Value::as_str)
                == Some(workflow_id.as_str()))
            .then(|| format!("Started run {run_id} in background")),
            data: json!({"wait_for_background":true,"workflow_id":workflow_id,"run_id":run_id})
                .as_object()
                .unwrap()
                .clone(),
            ..Default::default()
        })
    }

    async fn _run(
        self: &Arc<Self>,
        call: &ToolCall,
        prepared: Arc<WorkflowSource>,
        workflow_id: &str,
        run_id: &str,
        generation: &str,
    ) -> Result<ToolResult, String> {
        let directory = self.repository.root.join(workflow_id);
        let store = Arc::new(SharedWorkflowStore(Mutex::new(WorkflowRunStore::new(
            directory.join("results").join(run_id),
            directory.join("cache").join(generation),
            workflow_id,
            run_id,
            &prepared,
        )?)));
        let timeout = self.timeout.unwrap_or_else(|| subagent_budgets(100).1);
        let control = Arc::new(SubagentControl::new(
            &*self.workers.cancellation_factory,
            None,
        ));
        let run = WorkflowRun::new(
            self.workers.clone(),
            store,
            run_id.into(),
            control.clone(),
            timeout,
        );
        let this = self.clone();
        let call = call.clone();
        let workflow_id = workflow_id.to_owned();
        // Keep cleanup and report publication alive even if the awaiting caller goes away.
        let mut cancellation = CancelOnDrop(Some(control));
        let job = tokio::spawn(async move {
            this.run_and_archive(&call, &prepared, &workflow_id, run)
                .await
        });
        let outcome = job.await.map_err(|e| e.to_string())?;
        cancellation.0 = None;
        outcome
    }
    async fn run_and_archive(
        &self,
        call: &ToolCall,
        prepared: &WorkflowSource,
        workflow_id: &str,
        mut run: WorkflowRun,
    ) -> Result<ToolResult, String> {
        let run_id = run.run_id.clone();
        let directory = run.store.run_directory();
        let (abort, registration) = AbortHandle::new_pair();
        let cancel: Box<dyn Fn() + Send + Sync> = Box::new(move || abort.abort());
        run.control.bind_task(Some(Arc::new(cancel)));
        self.workers.event_sink.emit(
            &SubagentRunStarted {
                run_id: run_id.clone(),
                tasks: vec![],
                model_labels: vec![],
                controls: vec![],
                name: prepared
                    .filename
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into(),
                phased: true,
                run_control: Some(run.control.clone()),
            }
            .into(),
        );

        let deadline = run.deadline;
        let result = timeout_at(
            deadline,
            Abortable::new(
                async {
                    run.check_deadline()?;
                    if let Err(failure) = run_native(prepared, &directory, &mut run).await {
                        return Err(LoopError::Failed(run.error.clone().unwrap_or(failure)));
                    }
                    run.finalize().await
                },
                registration,
            ),
        )
        .await;
        run.control.bind_task(None);
        let (mut status, mut error, timed_out) = match result {
            Err(_) => ("error", Some(TIMEOUT.to_owned()), true),
            Ok(Err(_)) | Ok(Ok(Err(LoopError::Cancelled))) => {
                ("cancelled", Some("Workflow cancelled".into()), false)
            }
            Ok(Ok(Err(e))) => {
                let msg = e.to_string();
                let timed_out = msg == TIMEOUT;
                ("error", Some(msg.chars().take(4000).collect()), timed_out)
            }
            Ok(Ok(Ok(()))) => ("ok", None, false),
        };
        let cancelled = status == "cancelled" || timed_out;
        if cancelled {
            // Dropping the host future stops the owned workflow process.
            // Persist each registered, unfinished task exactly once before closing its store.
            let incomplete = {
                let store = run.store.0.lock();
                store
                    .tasks
                    .iter()
                    .filter(|(index, _)| !store.results.contains_key(*index))
                    .map(|(index, (_, task, _))| SubagentResult {
                        task_index: *index,
                        status: "cancelled".into(),
                        error: Some("cancelled".into()),
                        phase: task.phase.clone().unwrap_or_default(),
                        label: task.label.clone().unwrap_or_default(),
                        ..Default::default()
                    })
                    .collect::<Vec<_>>()
            };
            for result in incomplete {
                run.store.append(result, 0).await?;
            }
        }
        let orchestrator = run.orchestrator.clone();
        if let Err(e) = tokio::task::spawn_blocking(move || orchestrator.close(cancelled))
            .await
            .map_err(|e| e.to_string())?
        {
            status = "error";
            error = Some(format!("Workflow cleanup failed: {e}"));
        }
        let git = if run.publish.is_empty() {
            None
        } else {
            let store = run.store.0.lock();
            let state = run.orchestrator.state.lock();
            let selected_tasks = run
                .publish
                .iter()
                .map(|n| &store.tasks[&(*n as i64)].0)
                .collect::<Vec<_>>();
            Some(json!({"selected_tasks":selected_tasks,"status":state.merge_status,"integration_review":state.integration_review,
                "published_revision":state.integration_revision,"branch":state.integration_branch,"worktree":state.integration_worktree}).as_object().unwrap().clone())
        };
        let (report_path, results, effects) = {
            let mut store = run.store.0.lock();
            store.finish(status, run.summary.clone(), error.as_deref(), git)?;
            let results = store.results.values().cloned().collect();
            let mut effects = vec![];
            for (index, worker) in &store.results {
                if worker.worktree_path.is_none()
                    && store.origins.get(index) == Some(&store.tasks[index].0)
                {
                    for path in &worker.files_changed {
                        effects.push(ResourceEffect {
                            kind: "modify".into(),
                            resource: path.clone(),
                            metadata: JsonMap::from_iter([(
                                "resource_type".into(),
                                "filesystem".into(),
                            )]),
                            ..Default::default()
                        })
                    }
                }
            }
            (store.report_path.clone(), results, effects)
        };
        self.workers.event_sink.emit(
            &SubagentRunFinished {
                run_id: run_id.clone(),
                results,
                status: status.into(),
                error: error.clone().unwrap_or_default(),
            }
            .into(),
        );
        if let Err(failure) = self.workers.archive(&run_id).await {
            self.workers.diagnostics.record(
                "error",
                "workflow.session_archive_failed",
                "Workflow report saved but session archive failed",
                json!({"run_id":run_id,"error":failure})
                    .as_object()
                    .unwrap(),
            );
        }
        let mut result = json!({"workflow_id":workflow_id,"run_id":run_id,"status":status,"report_path":report_path});
        if let Some(error) = error {
            result["error"] = Value::String(
                error
                    .lines()
                    .next()
                    .unwrap_or_default()
                    .chars()
                    .take(500)
                    .collect(),
            )
        }
        let output = if status != "ok" {
            json_dumps(&result, false)
        } else if let Some(text) = run.summary.as_str() {
            text.into()
        } else {
            json_dumps(&run.summary, false)
        };
        Ok(ToolResult {
            name: "workflow".into(),
            status: if status == "ok" { "ok" } else { "error" }.into(),
            output,
            command: call.command.clone(),
            exit_code: i64::from(status != "ok"),
            result_kind: "workflow".into(),
            data: result.as_object().unwrap().clone(),
            model_output: (status != "ok"
                && call.args.get("workflow") == result.get("workflow_id"))
            .then(|| {
                result.as_object_mut().unwrap().remove("workflow_id");
                result.to_string()
            }),
            effects,
            ..Default::default()
        })
    }
}

struct CancelOnDrop(Option<Arc<dyn SubagentControlPort>>);
impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        if let Some(control) = self.0.take() {
            control.request_cancel();
        }
    }
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        operation: call.tool_name.clone(),
        resources: vec![call.args.get("workflow").map(value_text).unwrap_or_default()],
        parameters: call.args.clone(),
        risk: RiskAssessment {
            level: "tool".into(),
            facts: vec!["Runs native Rust workflow code with the user's permissions".into()],
        },
        ..Default::default()
    }
}
pub async fn execute_unbound(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires injected workflow collaborators",
        call.tool_name
    ))
}
pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    let descriptor=ToolDescriptor{
        name:"workflow".into(),description:"Run a native Rust workflow from the project or by saved ID".into(),
        input_schema:json!({"type":"object","properties":{"workflow":{"type":"string","description":"A saved workflow ID, or the filename or path of a .rs source or prebuilt .workflow inside the project's .necli/workflow directory"}},"required":["workflow"],"additionalProperties":false}).as_object().unwrap().clone(),
        policy:ToolPolicy{allowed_modes:[AgentMode::SWARM].into_iter().collect(),scheduling:"serial".into(),stream_phase:"after_stream".into(),delegation:true,..Default::default()},
        category:"agent".into(),result_kind:"workflow".into(),nonblank_arguments:vec!["workflow".into()],..Default::default()
    };
    let mut registration = RegisteredTool::new(
        descriptor,
        ToolHandler::Async(Arc::new(|call, _| {
            Box::pin(async move { execute_unbound(&call).await })
        })),
        assess_permission,
    );
    registration.requires_unrestricted_filesystem = true;
    registration
});
