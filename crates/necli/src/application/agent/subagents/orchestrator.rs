use super::super::{
    loop_kernel::{LoopError, LoopResult},
    subagent_api::{
        _ApiSubagentRunner, resolve_subagent_task_model, run_api_subagents, MergeDependencies,
        RunApiSubagentsOptions, SubagentDependencies, WorkerLeases, WorkerOptions, WorkerResponse,
    },
};
use super::{
    integration_review::assess_integration_review,
    scheduler::MIN_SUBAGENT_NETWORK_TIMEOUT,
    store::{SubagentStore, SubagentStoreFactory},
};
use crate::{
    application::{
        model_request_scope::model_request_scope, prompts::runtime_events::runtime_user_message,
        workspace_context::resolve_non_strict,
    },
    core::{
        models::{
            agent::ModelSelection,
            agent_events::{SubagentProgressEvent, SubagentWorkerRegistered},
            subagents::{SubagentResult, SubagentTask},
            workspace::{WorkspaceHandoff, WorkspaceLease},
        },
        ports::{cancellation::SubagentControlPort, events::EventSink},
    },
};
use chrono::Local;
use futures::future::{AbortHandle, Abortable, BoxFuture};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::HashMap, fs, future::Future, ops::Deref, path::Path, sync::Arc};

/// Dynamic workflow persistence adds predecessor-aware lookup to the ordinary run store.
pub trait WorkflowStore: SubagentStore {
    fn lookup(
        &self,
        index: i64,
        task: &SubagentTask,
        settings: (bool, &str),
        base: &str,
        workspace_from: &[i64],
    ) -> Result<Option<(SubagentResult, String)>, String>;
    fn append_cached<'a>(
        &'a self,
        result: SubagentResult,
        cached_from: &'a str,
    ) -> BoxFuture<'a, Result<(), String>>;
}
pub type BeforePublish = Arc<dyn Fn() -> LoopResult<()> + Send + Sync>;
pub type AuxControlFactory = Arc<dyn Fn() -> Arc<dyn SubagentControlPort> + Send + Sync>;
#[derive(Clone)]
pub struct OrchestratorConfig {
    pub model: ModelSelection,
    pub working_dir: String,
    pub event_sink: Arc<dyn EventSink>,
    pub run_id: String,
    pub controls: Vec<Arc<dyn SubagentControlPort>>,
    pub max_concurrency: i64,
    pub dependencies: SubagentDependencies,
    pub store_factory: Arc<dyn SubagentStoreFactory>,
    pub isolate: bool,
    pub start_from: String,
    pub aux_control_factory: Option<AuxControlFactory>,
}
#[derive(Default)]
pub struct OrchestratorState {
    pub _isolate: bool,
    pub _start_from: String,
    pub _handoff: Option<WorkspaceHandoff>,
    pub _base_sha: Option<String>,
    pub run_dir: Option<String>,
    pub merge_status: String,
    pub _merge_transcripts: Vec<String>,
    pub _integration_leases: Vec<WorkspaceLease>,
    pub integration_branch: String,
    pub integration_worktree: String,
    pub integration_review: String,
    pub integration_revision: Option<String>,
    pub _integration_slot: i64,
    pub _next_worker_index: i64,
    pub _retained_worktrees: IndexMap<String, Value>,
    pub _store: Option<Arc<dyn SubagentStore>>,
    pub workflow_store: Option<Arc<dyn WorkflowStore>>,
    pub _task_leases: IndexMap<usize, WorkspaceLease>,
}
pub struct SubagentOrchestrator {
    pub config: OrchestratorConfig,
    pub state: Mutex<OrchestratorState>,
    pub _proof: String,
}
impl Deref for SubagentOrchestrator {
    type Target = OrchestratorConfig;
    fn deref(&self) -> &Self::Target {
        &self.config
    }
}
async fn blocking<T: Send + 'static>(
    f: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> LoopResult<T> {
    tokio::task::spawn_blocking(f)
        .await
        .map_err(|e| LoopError::Failed(e.to_string()))?
        .map_err(Into::into)
}
fn err(e: impl ToString) -> LoopError {
    LoopError::Failed(e.to_string())
}
fn description(e: &LoopError) -> String {
    match e {
        LoopError::Cancelled => "CancelledError: ".into(),
        LoopError::Failed(msg)
            if msg
                .split_once(": ")
                .is_some_and(|(k, _)| k.ends_with("Error")) =>
        {
            msg.clone()
        }
        _ => format!("RuntimeError: {e}"),
    }
}
enum Registration {
    Integration,
    Task(usize),
}
struct BoundControl(Arc<dyn SubagentControlPort>);
impl Drop for BoundControl {
    fn drop(&mut self) {
        self.0.bind_task(None);
    }
}
struct FinishOnCancel<'a> {
    orchestrator: &'a SubagentOrchestrator,
    worker: &'a _ApiSubagentRunner,
    message: &'static str,
    armed: bool,
}
impl Drop for FinishOnCancel<'_> {
    fn drop(&mut self) {
        if self.armed {
            self.orchestrator
                ._finish_worker(self.worker, "", self.message)
        }
    }
}
impl SubagentOrchestrator {
    pub fn new(config: OrchestratorConfig) -> Arc<Self> {
        let state = Mutex::new(OrchestratorState {
            _isolate: config.isolate,
            _start_from: config.start_from.clone(),
            _integration_slot: 1000,
            ..Default::default()
        });
        let path = std::path::absolute(&config.working_dir)
            .unwrap_or_else(|_| config.working_dir.clone().into());
        let _proof = format!(
            "Working directory: {}\nToday's date: {}",
            path.display(),
            Local::now().format("%a %b %d %H:%M:%S %Y")
        );
        Arc::new(Self {
            config,
            state,
            _proof,
        })
    }
    fn store(&self) -> LoopResult<Arc<dyn SubagentStore>> {
        self.state
            .lock()
            ._store
            .clone()
            .ok_or_else(|| "Run store has not been opened".into())
    }
    pub fn _register_worker(&self, worker: &_ApiSubagentRunner, label: &str, phase: &str) {
        self.event_sink.emit(
            &SubagentWorkerRegistered {
                run_id: self.run_id.clone(),
                index: worker.index,
                label: label.into(),
                role: worker.role.clone(),
                phase: phase.into(),
                model_label: worker.model_id.clone(),
                prompt: worker.prompt.chars().take(12000).collect(),
                control: worker.control.clone(),
                task: None,
            }
            .into(),
        );
        self.event_sink.emit(&worker.progress("started").into());
    }
    pub fn _finish_worker(&self, worker: &_ApiSubagentRunner, response: &str, error: &str) {
        let (kind, text) = if error.is_empty() {
            ("done", response)
        } else {
            ("error", error)
        };
        self.event_sink.emit(
            &SubagentProgressEvent {
                text: text.into(),
                ..worker.progress(kind)
            }
            .into(),
        );
    }
    async fn _create_workspace(
        self: &Arc<Self>,
        slot: i64,
        register: Registration,
        base_sha: Option<&str>,
    ) -> LoopResult<WorkspaceLease> {
        let base = base_sha
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .or_else(|| self.state.lock()._base_sha.clone());
        let this = self.clone();
        // Registration lives with creation, so dropping the waiter cannot orphan a checkout.
        blocking(move || {
            let lease = this.dependencies.provisioner.create_integration(
                Path::new(&this.working_dir),
                &this.run_id,
                slot,
                base.as_deref(),
            )?;
            let mut s = this.state.lock();
            match register {
                Registration::Integration => s._integration_leases.push(lease.clone()),
                Registration::Task(index) => {
                    s._task_leases.insert(index, lease.clone());
                }
            }
            Ok(lease)
        })
        .await
    }
    fn next_slot(&self) -> i64 {
        let mut s = self.state.lock();
        s._integration_slot += 1;
        s._integration_slot
    }
    pub async fn _new_integration(self: &Arc<Self>) -> LoopResult<WorkspaceLease> {
        self._create_workspace(self.next_slot(), Registration::Integration, None)
            .await
    }
    pub async fn _run_bound_worker(
        &self,
        worker: &_ApiSubagentRunner,
        start: impl Future<Output = LoopResult<WorkerResponse>>,
    ) -> LoopResult<WorkerResponse> {
        let (abort, registration) = AbortHandle::new_pair();
        let callback: Box<dyn Fn() + Send + Sync> = Box::new(move || abort.abort());
        worker.control.bind_task(Some(Arc::new(callback)));
        let _bound = BoundControl(worker.control.clone());
        Abortable::new(start, registration)
            .await
            .map_err(|_| LoopError::Cancelled)?
    }
    pub async fn _merge_branches(
        self: &Arc<Self>,
        target: &WorkspaceLease,
        sources: &[WorkspaceLease],
        results: &[SubagentResult],
        store: Arc<dyn SubagentStore>,
        proof: &str,
        phase: &str,
    ) -> LoopResult<()> {
        if sources.is_empty() {
            return Err("No branches supplied to integration".into());
        }
        let mut lease = target.clone();
        lease.path = resolve_non_strict(&lease.path).map_err(err)?;
        let worker = self._make_merge_runner(
            store,
            proof,
            Some(lease),
            Self::_merge_context(target, sources, results),
        )?;
        self._register_worker(&worker, "Merge branches", phase);
        let mut guard = FinishOnCancel {
            orchestrator: self,
            worker: &worker,
            message: "Merge was interrupted",
            armed: true,
        };
        let result=model_request_scope(MIN_SUBAGENT_NETWORK_TIMEOUT,async{
            let work=async{
                let mut last_error="No integrated commits".to_string();
                for attempt in 0..4{
                    if worker.control.cancel_requested(){return Err(LoopError::Cancelled)}
                    let (response,_,error)=if attempt==0{
                        self._run_bound_worker(&worker,worker.run(None,true)).await?
                    }else{
                        worker.state.lock().messages.push(runtime_user_message("integration_validation_failed",&format!("Integration validation failed. Complete the pending merge in YOUR integration worktree, using Git as needed. Do not touch the user checkout. Attempt {attempt}/3. Last error: {last_error}"))?.into());
                        self._run_bound_worker(&worker,worker._run_kernel(true)).await?
                    };
                    let branches=sources.iter().map(|s|s.branch.as_str()).collect::<Vec<_>>().join(", ");
                    let answer=error.as_deref().filter(|e|!e.is_empty()).unwrap_or(if response.is_empty(){"no response"}else{&response});
                    self.state.lock()._merge_transcripts.push(format!("Integration branch {}, source branches {branches}, attempt {}: {answer}",target.branch,attempt+1));
                    if let Some(e)=error.filter(|s|!s.is_empty()){last_error=e;continue}
                    let provisioner=self.dependencies.provisioner.clone();let to=target.clone();let from=sources.to_vec();
                    match blocking(move||provisioner.validate_integration(&to,&from)).await{
                        Ok(())=>{self._finish_worker(&worker,&response,"");return Ok(())}
                        Err(e)=>last_error=e.to_string(),
                    }
                }
                self._finish_worker(&worker,"",&format!("merge agent failed: {last_error}"));
                Err(format!("merge agent failed after 3 nudges: {last_error}").into())
            };
            Ok(work.await)
        }).await?;
        guard.armed = matches!(result, Err(LoopError::Cancelled));
        result
    }
    pub async fn _review_integration(
        &self,
        target: &WorkspaceLease,
        tasks: &[SubagentTask],
        results: &[SubagentResult],
        store: Arc<dyn SubagentStore>,
        proof: &str,
    ) -> LoopResult<(bool, String)> {
        let review_lease = self
            .dependencies
            .provisioner
            .create_integration_review(target, self.next_slot())?;
        self.state
            .lock()
            ._integration_leases
            .push(review_lease.clone());
        let criteria: Vec<_> = tasks
            .iter()
            .enumerate()
            .filter(|(_, t)| matches!(t.role.as_str(), "implement" | "verify"))
            .flat_map(|(index, task)| {
                task.acceptance
                    .iter()
                    .enumerate()
                    .map(move |(n, c)| (format!("{}.{}", index + 1, n + 1), c.clone()))
            })
            .collect();
        let details = tasks
            .iter()
            .zip(results)
            .enumerate()
            .filter(|(_, (t, _))| t.role == "implement")
            .map(|(index, (task, result))| {
                let label = task
                    .label
                    .as_deref()
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&task.role);
                let mut changed: Vec<_> =
                    result.changed_ranges.keys().map(String::as_str).collect();
                changed.sort_unstable();
                format!(
                    "Task {} ({label}), acceptance: {}\nChanged files: {}",
                    index + 1,
                    task.acceptance.join("; "),
                    changed.join(", ")
                )
            })
            .collect::<Vec<_>>()
            .join("\n");
        let prompt=format!("INTEGRATION REVIEW. Independently test the FINAL combined code in your assigned worktree. Focus on cross-component behavior and regressions introduced by integration, not the history of how branches were merged. Read the relevant changed files and run targeted integration/regression checks. Mark any untested criterion ❌. Do not modify code. Report evidence in CHECKED, GOAL, OUTSTANDING.\n{details}");
        let worker = self.make_aux_worker(
            "verify",
            store.clone(),
            proof,
            Some(review_lease.clone()),
            prompt,
            criteria,
        )?;
        self._register_worker(&worker, "Integration verify", "Integration verify");
        let mut guard = FinishOnCancel {
            orchestrator: self,
            worker: &worker,
            message: "CancelledError: ",
            armed: true,
        };
        let result:LoopResult<(bool,String)>=async{
            let (response,iterations,error)=model_request_scope(MIN_SUBAGENT_NETWORK_TIMEOUT,async{
                Ok(self._run_bound_worker(&worker,worker.run(None,true)).await)
            }).await??;
            let observed=worker.state.lock().observed_checks;
            let (mut passed,mut report)=if let Some(e)=error.filter(|e|!e.is_empty()){
                (false,format!("review execution failed: {e}"))
            }else{assess_integration_review(&response,&worker.goal_items,observed)};
            let provisioner=self.dependencies.provisioner.clone();
            if blocking(move||provisioner.has_uncommitted_changes(&review_lease)).await?{
                passed=false;report.push_str("; review worktree was modified");
            }
            let status=if passed{"ok"}else{"failed"};
            self.state.lock().integration_review=status.into();
            self._finish_worker(&worker,&response,if passed{""}else{&report});
            Self::_write_integration_review(store.as_ref(),&format!("status: {status}\nreason: {report}\nmodel: {}/{}\niterations: {iterations}\nobserved checks: {observed}\n\n{response}",worker.provider_id,worker.model_id))?;
            Ok((passed,report))
        }.await;
        guard.armed = false;
        if let Err(e) = &result {
            self.state.lock().integration_review = "error".into();
            let text = description(e);
            self._finish_worker(&worker, "", &text);
            Self::_write_integration_review(
                store.as_ref(),
                &format!("status: error\nerror: {text}"),
            )?;
        }
        result
    }
    pub fn _write_integration_review(store: &dyn SubagentStore, text: &str) -> LoopResult<()> {
        let dir = store.run_directory().join("results");
        fs::create_dir_all(&dir).map_err(err)?;
        fs::write(dir.join("integration_verify.md"), text).map_err(err)
    }
    #[allow(clippy::too_many_arguments)]
    pub async fn _merge_final(
        self: &Arc<Self>,
        eligible: &[WorkspaceLease],
        results: &[SubagentResult],
        store: Arc<dyn SubagentStore>,
        proof: &str,
        tasks: Option<&[SubagentTask]>,
        snapshots_only: bool,
        before_publish: Option<BeforePublish>,
    ) -> LoopResult<String> {
        if eligible.is_empty() {
            return Ok("merge: no committed implementation changes".into());
        }
        let (mut handoff, start_from) = {
            let s = self.state.lock();
            (s._handoff.clone(), s._start_from.clone())
        };
        if handoff.is_none() {
            let resolved = self.dependencies.provisioner.resolve_handoff(
                Path::new(&self.working_dir),
                &start_from,
                false,
            )?;
            let mut s = self.state.lock();
            s._base_sha = Some(resolved.base_sha.clone());
            s._handoff = Some(resolved.clone());
            handoff = Some(resolved);
        }
        let target = self._new_integration().await?;
        let publish_target = || {
            let mut s = self.state.lock();
            s.integration_branch = target.branch.clone();
            s.integration_worktree = target.path.to_string_lossy().into_owned();
        };
        if snapshots_only {
            publish_target()
        }
        let merge: LoopResult<()> = async {
            if snapshots_only {
                let p = self.dependencies.provisioner.clone();
                let to = target.clone();
                let sources = eligible.to_vec();
                blocking(move || p.inherit(&to, &sources)).await?;
                let p = self.dependencies.provisioner.clone();
                let to = target.clone();
                let sources = eligible.to_vec();
                blocking(move || p.validate_integration(&to, &sources)).await
            } else {
                self._merge_branches(
                    &target,
                    eligible,
                    results,
                    store.clone(),
                    proof,
                    "Final merge",
                )
                .await
            }
        }
        .await;
        if let Err(e) = merge {
            Self::_write_merge_log(store.as_ref(), &self.state.lock()._merge_transcripts)?;
            if e == LoopError::Cancelled {
                return Err(e);
            }
            return Ok(format!("merge: failed in integration branch {}: {e}; user checkout unchanged; source branches retained",target.branch));
        }
        publish_target();
        let report = store
            .run_directory()
            .join("results")
            .join("integration_verify.md");
        if let Some(tasks) = tasks {
            match self._review_integration(&target,tasks,results,store.clone(),proof).await{
                Err(LoopError::Cancelled)=>return Err(LoopError::Cancelled),
                Err(e)=>return Ok(format!("merge: not published; integration review error: {e}; integration branch: {}; user checkout unchanged",target.branch)),
                Ok((false,reason))=>return Ok(format!("merge: not published; integration review failed: {reason}; integration branch: {}; review: {}; user checkout unchanged",target.branch,report.display())),
                Ok((true,_))=>{}
            }
        }
        if let Some(before_publish) = before_publish {
            tokio::task::yield_now().await;
            before_publish()?;
        }
        let published = match self.dependencies.provisioner.publish_handoff(
            Path::new(&self.working_dir),
            &target,
            handoff.as_ref().unwrap(),
        ) {
            Ok(p) => p,
            Err(e) => {
                Self::_write_merge_log(store.as_ref(), &self.state.lock()._merge_transcripts)?;
                return Ok(format!("merge: not published; integration branch: {}; integration worktree: {}; reason: {e}",target.branch,target.path.display()));
            }
        };
        self.state.lock().integration_revision = Some(published.clone());
        Self::_write_merge_log(store.as_ref(), &self.state.lock()._merge_transcripts)?;
        let revision: String = published.chars().take(12).collect();
        let branches = eligible
            .iter()
            .map(|lease| lease.branch.as_str())
            .collect::<Vec<_>>()
            .join(", ");
        let review = if tasks.is_some() {
            format!(
                "integration review: {}; report: {}; ",
                self.state.lock().integration_review,
                report.display()
            )
        } else {
            String::new()
        };
        Ok(format!("merge: ok; published revision: {revision}; integration branch: {}; integration worktree: {}; sources: {branches}; {review}user checkout unchanged",target.branch,target.path.display()))
    }
    pub async fn _merge_dependencies(
        self: &Arc<Self>,
        sources: &[WorkspaceLease],
        results: &[SubagentResult],
        store: Arc<dyn SubagentStore>,
        proof: &str,
    ) -> LoopResult<WorkspaceLease> {
        let target = self._new_integration().await?;
        self._merge_branches(&target, sources, results, store, proof, "Dependency merge")
            .await?;
        Ok(target)
    }
    fn make_aux_worker(
        &self,
        role: &str,
        store: Arc<dyn SubagentStore>,
        proof: &str,
        lease: Option<WorkspaceLease>,
        prompt: String,
        goal_items: Vec<(String, String)>,
    ) -> LoopResult<Arc<_ApiSubagentRunner>> {
        let d = &self.dependencies;
        let control = match &self.aux_control_factory {
            Some(f) => f(),
            None => self
                .controls
                .first()
                .cloned()
                .ok_or("Missing auxiliary control")?,
        };
        let index = {
            let mut s = self.state.lock();
            let index = s._next_worker_index;
            s._next_worker_index += 1;
            index
        };
        let preset = d.preset_service.load(role)?.filter(|p| {
            p.path
                .as_ref()
                .and_then(|path| path.parent())
                .is_some_and(|parent| parent == d.preset_service.repository.directory())
        });
        let (provider_id, model_id) = resolve_subagent_task_model(
            None,
            None,
            preset.as_ref().and_then(|p| p.model.as_deref()),
            Some(role),
            None,
            &self.model.provider_id,
            &self.model.model_id,
            &d.routes,
            &d.providers,
            preset.as_ref().and_then(|p| p.provider.as_deref()),
        );
        let worker = _ApiSubagentRunner::new(WorkerOptions {
            index,
            prompt,
            provider_id,
            model_id,
            proof: proof.into(),
            event_sink: self.event_sink.clone(),
            run_id: self.run_id.clone(),
            control: control.clone(),
            lease,
            role: role.into(),
            project_root: self.working_dir.clone(),
            model_access: d.model_access.clone(),
            prompt_assembler: (d.prompt_assembler_factory)(),
            prompt_builder: d.prompt_builder.clone(),
            build_system_extension: d.build_system_extension.clone(),
            catalog: d.catalog.clone(),
            executor: (d.executor_factory)(control, role, preset.as_ref()),
            store,
            foreground_timeout_seconds: d.foreground_timeout_seconds,
            diagnostics: d.diagnostics.clone(),
            dep_context: String::new(),
            brief: String::new(),
            goal_items,
            preset,
            allowed_verify_cwds: vec![],
            max_context_tokens: 500_000,
            max_wall_sec: 3600.,
            effort: "default".into(),
            code: false,
            first_response: None,
            schema: None,
        })?;
        worker.state.lock().emit_terminal_event = false;
        Ok(worker)
    }
    pub fn _make_merge_runner(
        &self,
        store: Arc<dyn SubagentStore>,
        proof: &str,
        target: Option<WorkspaceLease>,
        prompt: String,
    ) -> LoopResult<Arc<_ApiSubagentRunner>> {
        self.make_aux_worker("merge", store, proof, target, prompt, vec![])
    }
    pub fn _merge_context(
        target: &WorkspaceLease,
        sources: &[WorkspaceLease],
        results: &[SubagentResult],
    ) -> String {
        let reports = results
            .iter()
            .map(|r| {
                let ranges = r
                    .changed_ranges
                    .iter()
                    .map(|(path, ranges)| format!("{path}: {}", ranges.join(", ")))
                    .collect::<Vec<_>>()
                    .join("\n");
                format!(
                    "Task {} ({}): {}\n{ranges}",
                    r.task_index + 1,
                    r.branch.as_deref().unwrap_or("None"),
                    r.response
                )
            })
            .collect::<Vec<_>>()
            .join("\n");
        let branches = sources
            .iter()
            .map(|source| format!("- {}", source.branch))
            .collect::<Vec<_>>()
            .join("\n");
        let reports = if reports.is_empty() {
            "Not available"
        } else {
            &reports
        };
        format!("Integrate ALL source branches into the NEW integration branch below. You own Git operations in this worktree, including merge and conflict resolution.\nIntegration branch: {}\nWorking directory: {}\nSource branches, in order:\n{branches}\nFor each source run git merge --no-ff --no-edit <branch>. Resolve conflicts with patch_file; stage and commit using git add and git commit. Use Git only in this integration worktree. Never push, reset, checkout, rebase, delete branches or touch the user's workspace. At the end, every source must be an ancestor of HEAD, with no pending merge or working changes.\nImplementation reports:\n{reports}",target.branch,target.path.display())
    }
    pub fn _write_merge_log(store: &dyn SubagentStore, lines: &[String]) -> LoopResult<()> {
        if !lines.is_empty() {
            let directory = store.run_directory().join("results");
            fs::create_dir_all(&directory).map_err(err)?;
            fs::write(directory.join("merge.md"), lines.join("\n\n")).map_err(err)?;
        }
        Ok(())
    }
    pub fn _retain_workspace(&self, lease: &WorkspaceLease, kind: &str, reason: &str) {
        let path = lease.path.to_string_lossy().into_owned();
        self.state.lock()._retained_worktrees.insert(
            path.clone(),
            json!({"kind":kind,"path":path,"branch":lease.branch,"reason":reason}),
        );
    }
    pub fn _write_recovery_report(&self) {
        let (directory, checkouts) = {
            let s = self.state.lock();
            let Some(directory) = s
                .run_dir
                .clone()
                .filter(|_| !s._retained_worktrees.is_empty())
            else {
                return;
            };
            (
                directory,
                s._retained_worktrees.values().cloned().collect::<Vec<_>>(),
            )
        };
        let write = || -> std::io::Result<()> {
            let directory = Path::new(&directory);
            fs::create_dir_all(directory)?;
            let report = directory.join("recovery.json");
            let payload = json!({"run_id":self.run_id,"project":self.working_dir,"retained_worktrees":checkouts});
            let temporary = report.with_extension("json.tmp");
            fs::write(
                &temporary,
                format!("{}\n", serde_json::to_string_pretty(&payload)?),
            )?;
            fs::rename(&temporary, &report)?;
            let mut lines=vec!["# Subagent recovery".to_string(),String::new(),"Some isolated worktrees were retained to avoid losing changes.".into(),"Inspect and copy or commit needed changes before removing a worktree.".into(),"Do not run \x60git worktree remove --force\x60 until you have recovered its files.".into(),String::new()];
            for item in &checkouts {
                let text = |k: &str| item[k].as_str().unwrap_or("");
                let path = text("path");
                let quoted = if !path.is_empty()
                    && path
                        .chars()
                        .all(|c| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c))
                {
                    path.to_owned()
                } else {
                    format!("'{}'", path.replace('\'', "'\"'\"'"))
                };
                lines.extend([
                    format!("## {}: {}", text("kind"), text("branch")),
                    format!("- Path: \x60{path}\x60"),
                    format!("- Reason: {}", text("reason")),
                    format!("- Inspect: \x60git -C {quoted} status --short\x60"),
                    String::new(),
                ]);
            }
            fs::write(directory.join("RECOVERY.md"), lines.join("\n"))?;
            self.dependencies.diagnostics.record(
                "warning",
                "subagents.workspace.recovery_report",
                "Subagent worktrees retained for manual recovery",
                json!({"report":report,"count":checkouts.len()})
                    .as_object()
                    .unwrap(),
            );
            Ok(())
        };
        if let Err(e) = write() {
            self.dependencies.diagnostics.record(
                "warning",
                "subagents.workspace.recovery_report_failed",
                "Could not write worktree recovery report",
                json!({"error":e.to_string()}).as_object().unwrap(),
            );
        }
    }
    pub fn _release_if_clean(&self, lease: &WorkspaceLease, kind: &str) {
        let p = &self.dependencies.provisioner;
        match p.has_uncommitted_changes(lease) {
            Ok(true) => {
                self._retain_workspace(lease, kind, "uncommitted changes");
                self.dependencies.diagnostics.record(
                    "warning",
                    "subagents.workspace.retained",
                    "Preserving worktree with unfinished changes",
                    json!({"kind":kind,"branch":lease.branch,"worktree":lease.path})
                        .as_object()
                        .unwrap(),
                );
            }
            Err(e) => {
                self._retain_workspace(lease, kind, &format!("inspection failed: {e}"));
                self.dependencies.diagnostics.record(
                    "warning",
                    "subagents.workspace.inspection_failed",
                    "Keeping worktree because clean state cannot be confirmed",
                    json!({"kind":kind,"branch":lease.branch,"error":e})
                        .as_object()
                        .unwrap(),
                );
            }
            Ok(false) => {
                if let Err(e) = p.release(lease) {
                    self._retain_workspace(lease, kind, &format!("cleanup failed: {e}"));
                    self.dependencies.diagnostics.record(
                        "warning",
                        "subagents.workspace.cleanup",
                        "Worktree cleanup failed",
                        json!({"kind":kind,"branch":lease.branch,"error":e})
                            .as_object()
                            .unwrap(),
                    );
                }
            }
        }
    }
    pub async fn open(
        &self,
        store: Arc<dyn WorkflowStore>,
        isolate: bool,
        start_from: &str,
    ) -> LoopResult<()> {
        {
            let mut s = self.state.lock();
            s.run_dir = Some(store.run_directory().to_string_lossy().into_owned());
            s._store = Some(store.clone());
            s.workflow_store = Some(store);
            s._isolate = isolate;
            s._start_from = start_from.to_owned();
        }
        if isolate {
            let p = self.dependencies.provisioner.clone();
            let root = self.working_dir.clone();
            let from = start_from.to_owned();
            let handoff =
                blocking(move || p.resolve_handoff(Path::new(&root), &from, true)).await?;
            let mut s = self.state.lock();
            s._base_sha = Some(handoff.base_sha.clone());
            s._handoff = Some(handoff);
        }
        Ok(())
    }
    pub async fn execute_phase(
        self: &Arc<Self>,
        tasks: Vec<SubagentTask>,
        controls: Vec<Arc<dyn SubagentControlPort>>,
        previous_tasks: Vec<SubagentTask>,
        previous_results: HashMap<usize, SubagentResult>,
        workspace_from: HashMap<usize, Vec<usize>>,
    ) -> LoopResult<Vec<SubagentResult>> {
        let offset = previous_tasks.len();
        let (store, isolate, start_from, base) = {
            let mut s = self.state.lock();
            s._next_worker_index = (offset + tasks.len()) as i64;
            (
                s.workflow_store
                    .clone()
                    .ok_or("Workflow store has not been opened")?,
                s._isolate,
                s._start_from.clone(),
                s._base_sha.clone().unwrap_or_default(),
            )
        };
        let mut leases = vec![None; tasks.len()];
        let mut cached_results = HashMap::new();
        if controls.len() < tasks.len() {
            return Err("Missing task control".into());
        }
        for (i, t) in tasks.iter().enumerate() {
            self.event_sink.emit(
                &SubagentWorkerRegistered {
                    run_id: self.run_id.clone(),
                    index: (offset + i) as i64,
                    label: t.label.clone().unwrap_or_default(),
                    role: t.role.clone(),
                    phase: t.phase.clone().unwrap_or_default(),
                    model_label: String::new(),
                    prompt: t.prompt.chars().take(12000).collect(),
                    control: controls[i].clone(),
                    task: Some(t.clone()),
                }
                .into(),
            );
        }
        for (i, t) in tasks.iter().enumerate() {
            let index = offset + i;
            let source_indexes = workspace_from
                .get(&index)
                .ok_or("Missing workspace dependency declaration")?
                .iter()
                .map(|n| *n as i64)
                .collect::<Vec<_>>();
            let hit = store.lookup(
                index as i64,
                t,
                (isolate, &start_from),
                &base,
                &source_indexes,
            )?;
            if let Some((mut result, origin)) = hit {
                let mut valid = true;
                if isolate {
                    valid = false;
                    if let Some(sha) = result.commit_sha.clone().filter(|s| !s.is_empty()) {
                        let p = self.dependencies.provisioner.clone();
                        let root = self.working_dir.clone();
                        let base_sha = base.clone();
                        let snapshot = sha.clone();
                        match blocking(move || {
                            p.has_snapshot(Path::new(&root), &base_sha, &snapshot)
                        })
                        .await
                        {
                            Err(e) => {
                                return self
                                    .setup_failed(
                                        &tasks,
                                        offset,
                                        &cached_results,
                                        &e.to_string(),
                                        true,
                                    )
                                    .await
                            }
                            Ok(false) => {}
                            Ok(true) => {
                                let lease = match self
                                    ._create_workspace(
                                        index as i64,
                                        Registration::Task(index),
                                        Some(&sha),
                                    )
                                    .await
                                {
                                    Ok(lease) => lease,
                                    Err(e) => {
                                        return self
                                            .setup_failed(
                                                &tasks,
                                                offset,
                                                &cached_results,
                                                &e.to_string(),
                                                true,
                                            )
                                            .await
                                    }
                                };
                                result.branch = Some(lease.branch);
                                result.worktree_path =
                                    Some(lease.path.to_string_lossy().into_owned());
                                valid = true;
                            }
                        }
                    }
                }
                if valid {
                    store.append_cached(result.clone(), &origin).await?;
                    self.event_sink.emit(
                        &SubagentProgressEvent {
                            run_id: self.run_id.clone(),
                            index: index as i64,
                            kind: "done".into(),
                            text: result.response.clone(),
                            model_label: result.model_label.clone(),
                            ..Default::default()
                        }
                        .into(),
                    );
                    cached_results.insert(index, result);
                    continue;
                }
            }
            if isolate
                && t.depends_on.iter().all(|n| {
                    previous_results
                        .get(&((*n - 1) as usize))
                        .is_some_and(|r| r.status == "ok")
                })
            {
                match self
                    ._create_workspace(index as i64, Registration::Task(index), None)
                    .await
                {
                    Ok(lease) => leases[i] = Some(lease),
                    Err(e) => {
                        return self
                            .setup_failed(&tasks, offset, &cached_results, &e.to_string(), true)
                            .await
                    }
                }
            }
        }
        let mut sources = HashMap::new();
        for (index, indexes) in workspace_from {
            let predecessors = indexes
                .iter()
                .map(|n| {
                    self._snapshot(
                        previous_results
                            .get(n)
                            .ok_or("Missing workspace predecessor")?,
                    )
                })
                .collect::<LoopResult<Vec<_>>>()?;
            sources.insert(index, predecessors);
        }
        self._execute_workers(
            tasks,
            controls,
            Arc::new(Mutex::new(leases)),
            None,
            previous_tasks,
            Some(previous_results),
            sources,
            cached_results,
        )
        .await
    }
    async fn setup_failed(
        &self,
        tasks: &[SubagentTask],
        offset: usize,
        cached: &HashMap<usize, SubagentResult>,
        error: &str,
        dynamic: bool,
    ) -> LoopResult<Vec<SubagentResult>> {
        let store = self.store()?;
        let mut results = Vec::new();
        for (i, task) in tasks.iter().enumerate() {
            let index = offset + i;
            if let Some(hit) = cached.get(&index) {
                results.push(hit.clone());
                continue;
            }
            let result = SubagentResult {
                task_index: index as i64,
                error: Some(error.into()),
                status: "error".into(),
                phase: task.phase.clone().unwrap_or_default(),
                label: task.label.clone().unwrap_or_default(),
                verdict: (dynamic && task.role == "verify" && task.schema.is_none())
                    .then(|| "fail".into()),
                ..Default::default()
            };
            self.event_sink.emit(
                &SubagentProgressEvent {
                    run_id: self.run_id.clone(),
                    index: index as i64,
                    kind: "error".into(),
                    text: error.into(),
                    ..Default::default()
                }
                .into(),
            );
            store
                .append(result.clone(), (tasks.len() + offset) as i64)
                .await?;
            results.push(result)
        }
        Ok(results)
    }
    pub fn _snapshot(&self, result: &SubagentResult) -> LoopResult<WorkspaceLease> {
        let mut lease = self
            .state
            .lock()
            ._task_leases
            .get(&(result.task_index as usize))
            .cloned()
            .ok_or("Missing task lease")?;
        lease.snapshot_sha = result.commit_sha.clone().unwrap_or_default();
        Ok(lease)
    }
    pub async fn finalize(
        self: &Arc<Self>,
        tasks: &[SubagentTask],
        results: &[SubagentResult],
        before_publish: BeforePublish,
    ) -> LoopResult<String> {
        if !results.is_empty() {
            let eligible = results
                .iter()
                .map(|r| self._snapshot(r))
                .collect::<LoopResult<Vec<_>>>()?;
            let status = self
                ._merge_final(
                    &eligible,
                    results,
                    self.store()?,
                    &self._proof,
                    Some(tasks),
                    true,
                    Some(before_publish),
                )
                .await?;
            self.state.lock().merge_status = status;
        }
        Ok(self.state.lock().merge_status.clone())
    }
    pub fn close(&self, cancelled: bool) -> LoopResult<()> {
        let (integrations, tasks, branch, published) = {
            let s = self.state.lock();
            if !s._merge_transcripts.is_empty() {
                Self::_write_merge_log(
                    s._store.as_deref().ok_or("Missing run store")?,
                    &s._merge_transcripts,
                )?
            }
            if !s._isolate {
                return Ok(());
            }
            (
                s._integration_leases.clone(),
                s._task_leases.clone(),
                s.integration_branch.clone(),
                s.merge_status.starts_with("merge: ok"),
            )
        };
        for lease in integrations {
            if cancelled || (lease.branch == branch && !published) {
                self._retain_workspace(
                    &lease,
                    "integration",
                    "cancelled or unpublished integration",
                )
            } else {
                self._release_if_clean(&lease, "integration")
            }
        }
        for lease in tasks.values() {
            if cancelled {
                self._retain_workspace(lease, "task", "workflow cancelled")
            } else {
                self._release_if_clean(lease, "task")
            }
        }
        self._write_recovery_report();
        Ok(())
    }
    #[allow(clippy::too_many_arguments)]
    async fn _execute_workers(
        &self,
        tasks: Vec<SubagentTask>,
        controls: Vec<Arc<dyn SubagentControlPort>>,
        leases: WorkerLeases,
        merge_dependencies: Option<MergeDependencies>,
        previous_tasks: Vec<SubagentTask>,
        previous_results: Option<HashMap<usize, SubagentResult>>,
        workspace_sources: HashMap<usize, Vec<WorkspaceLease>>,
        cached_results: HashMap<usize, SubagentResult>,
    ) -> LoopResult<Vec<SubagentResult>> {
        run_api_subagents(RunApiSubagentsOptions {
            tasks,
            proof: self._proof.clone(),
            default_provider_id: self.model.provider_id.clone(),
            default_model_id: self.model.model_id.clone(),
            event_sink: self.event_sink.clone(),
            run_id: self.run_id.clone(),
            controls,
            max_concurrency: self.max_concurrency,
            leases,
            project_root: self.working_dir.clone(),
            dependencies: self.dependencies.clone(),
            store: self.store()?,
            merge_dependencies,
            previous_tasks,
            previous_results,
            workspace_sources,
            cached_results,
        })
        .await
    }
    pub async fn run(
        self: &Arc<Self>,
        mut tasks: Vec<SubagentTask>,
    ) -> LoopResult<Vec<SubagentResult>> {
        tasks.truncate(100);
        self.state.lock()._next_worker_index = tasks.len() as i64;
        if tasks.is_empty() {
            return Ok(vec![]);
        }
        let store = self.store_factory.call(&self.run_id);
        self.state.lock()._store = Some(store.clone());
        store.initialize(tasks.len() as i64)?;
        let mut briefs = IndexMap::new();
        for task in &tasks {
            if !task.brief.is_empty() {
                briefs.entry(task.phase_index).or_insert(&task.brief);
            }
        }
        if !briefs.is_empty() {
            let directory = store.run_directory().join("briefs");
            fs::create_dir_all(&directory).map_err(err)?;
            for (index, brief) in briefs {
                fs::write(directory.join(format!("phase-{index}.md")), brief).map_err(err)?;
            }
        }
        let (isolate, start_from) = {
            let mut s = self.state.lock();
            s.run_dir = Some(store.run_directory().to_string_lossy().into_owned());
            (s._isolate, s._start_from.clone())
        };
        let mut leases = vec![None; tasks.len()];
        if isolate {
            let root = Path::new(&self.working_dir);
            let p = &self.dependencies.provisioner;
            let setup = p
                .resolve_handoff(root, &start_from, false)
                .and_then(|handoff| {
                    {
                        let mut s = self.state.lock();
                        s._base_sha = Some(handoff.base_sha.clone());
                        s._handoff = Some(handoff.clone());
                    }
                    p.prepare(
                        root,
                        &self.run_id,
                        tasks.len() as i64,
                        Some(&handoff.base_sha),
                    )
                });
            leases = match setup {
                Ok(prepared) => prepared.into_iter().map(Some).collect(),
                Err(e) => {
                    return self
                        .setup_failed(&tasks, 0, &HashMap::new(), &e, false)
                        .await
                }
            };
        }
        let leases = Arc::new(Mutex::new(leases));
        let mut guard = RunCleanup {
            orchestrator: self,
            store: store.clone(),
            leases: leases.clone(),
            active: true,
        };
        let result = async {
            let merge: Option<MergeDependencies> = if isolate {
                let this = self.clone();
                let store = store.clone();
                Some(Arc::new(move |sources, results| {
                    let this = this.clone();
                    let store = store.clone();
                    Box::pin(async move {
                        this._merge_dependencies(&sources, &results, store, &this._proof)
                            .await
                    })
                }))
            } else {
                None
            };
            let results = self
                ._execute_workers(
                    tasks.clone(),
                    self.controls.clone(),
                    leases.clone(),
                    merge,
                    vec![],
                    None,
                    HashMap::new(),
                    HashMap::new(),
                )
                .await?;
            if isolate
                && results
                    .iter()
                    .any(|r| r.error.as_deref().is_some_and(|s| !s.is_empty()))
            {
                self.state.lock().merge_status =
                    "merge: not published; task execution or verification failed".into();
                return Ok(results);
            }
            if isolate {
                let eligible: Vec<_> = {
                    let leases = leases.lock();
                    results
                        .iter()
                        .enumerate()
                        .filter(|(index, r)| {
                            tasks[*index].role == "implement"
                                && r.status == "ok"
                                && r.has_changes
                                && r.commits_count > 0
                        })
                        .filter_map(|(i, _)| leases[i].clone())
                        .collect()
                };
                let status = self
                    ._merge_final(
                        &eligible,
                        &results,
                        store,
                        &self._proof,
                        Some(&tasks),
                        false,
                        None,
                    )
                    .await?;
                self.state.lock().merge_status = status;
            }
            Ok(results)
        }
        .await;
        guard.cleanup()?;
        result
    }
}
struct RunCleanup<'a> {
    orchestrator: &'a SubagentOrchestrator,
    store: Arc<dyn SubagentStore>,
    leases: WorkerLeases,
    active: bool,
}
impl RunCleanup<'_> {
    fn cleanup(&mut self) -> LoopResult<()> {
        self.active = false;
        let o = self.orchestrator;
        let (integrations, branch) = {
            let s = o.state.lock();
            if !s._merge_transcripts.is_empty() {
                SubagentOrchestrator::_write_merge_log(self.store.as_ref(), &s._merge_transcripts)?
            }
            if !s._isolate {
                return Ok(());
            }
            (s._integration_leases.clone(), s.integration_branch.clone())
        };
        for integration in integrations {
            if integration.branch == branch {
                match o
                    .dependencies
                    .provisioner
                    .has_uncommitted_changes(&integration)
                {
                    Ok(true) => o._retain_workspace(
                        &integration,
                        "final-integration",
                        "unfinished integration changes",
                    ),
                    Err(e) => o._retain_workspace(
                        &integration,
                        "final-integration",
                        &format!("inspection failed: {e}"),
                    ),
                    Ok(false) => {}
                }
            } else {
                o._release_if_clean(&integration, "integration")
            }
        }
        let leases = self.leases.lock().clone();
        for lease in leases.iter().flatten() {
            o._release_if_clean(lease, "task")
        }
        o._write_recovery_report();
        Ok(())
    }
}
impl Drop for RunCleanup<'_> {
    fn drop(&mut self) {
        if self.active {
            let _ = self.cleanup();
        }
    }
}
