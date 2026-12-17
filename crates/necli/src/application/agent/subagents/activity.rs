use crate::{
    application::sessions::service::SharedSession,
    core::{
        models::{
            archive::PayloadMapping, events::AgentEvent, primitives::JsonMap,
            subagents::SubagentTask,
        },
        ports::{cancellation::SubagentControlPort, events::EventSink},
    },
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn active(status: &Value) -> bool {
    matches!(
        status.as_str(),
        Some("pending" | "queued" | "running" | "waiting")
    )
}
fn worker(task: Option<&SubagentTask>, index: i64, model_label: &str) -> Value {
    let mut fields = task
        .map(|t| json!(t))
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    fields.remove("preset_snapshot");
    fields.extend(json!({"index":index+1,"status":"pending","model_label":model_label,"calls":[],"started_at":null,"finished_at":null,"iteration":0,"usage":{},"output":""}).as_object().unwrap().clone());
    Value::Object(fields)
}
fn index(worker: &Value) -> Result<i64, String> {
    worker["index"]
        .as_i64()
        .ok_or_else(|| "missing worker index".into())
}
fn workers(run: &mut JsonMap) -> Result<&mut Vec<Value>, String> {
    run.get_mut("workers")
        .and_then(Value::as_array_mut)
        .ok_or_else(|| "missing run workers".into())
}
type Controls = HashMap<(String, i64), Arc<dyn SubagentControlPort>>;
fn flags(controls: &Controls, id: &str, worker: &mut Value) -> Result<(), String> {
    let control = controls
        .get(&(id.into(), index(worker)? - 1))
        .ok_or("missing worker control")?;
    worker["cancel_requested"] = control.cancel_requested().into();
    worker["in_tool_thread"] = control.in_tool_thread().into();
    Ok(())
}
#[derive(Default)]
struct State {
    runs: IndexMap<String, PayloadMapping>,
    controls: Controls,
    session: Option<SharedSession>,
}
#[derive(Default)]
pub struct SubagentActivity {
    state: Mutex<State>,
}
impl SubagentActivity {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn bind_session(&self, session: SharedSession) {
        let mut state = self.state.lock();
        if state
            .session
            .as_ref()
            .is_some_and(|s| Arc::ptr_eq(s, &session))
        {
            return;
        }
        state.runs = session
            .lock()
            .task_runs
            .iter()
            .filter_map(|m| Some((m.metadata().get("id")?.as_str()?.into(), m.clone())))
            .collect();
        state.session = Some(session);
        state.controls.clear();
    }
    pub fn try_emit(&self, event: &AgentEvent) -> Result<(), String> {
        let mut state = self.state.lock();
        let State {
            runs,
            controls,
            session,
        } = &mut *state;
        let id = match event {
            AgentEvent::SubagentRunStarted(e) => {
                let mut workers = vec![];
                for (i, task) in e.tasks.iter().enumerate() {
                    workers.push(worker(
                        Some(task),
                        i as i64,
                        e.model_labels.get(i).ok_or("missing worker model")?,
                    ));
                    controls.insert(
                        (e.run_id.clone(), i as i64),
                        e.controls.get(i).ok_or("missing worker control")?.clone(),
                    );
                }
                if let Some(control) = &e.run_control {
                    controls.insert((e.run_id.clone(), -1), control.clone());
                }
                let run = json!({"id":e.run_id,"name":e.name,"phased":e.phased,"status":"running","started_at":now(),"finished_at":null,"workers":workers,"results":[]});
                runs.insert(e.run_id.clone(), run.as_object().unwrap().clone().into());
                return Ok(());
            }
            AgentEvent::SubagentRunArchiveCompleted(e) if e.saved && session.is_some() => {
                let session = session.as_ref().unwrap().lock();
                let run = session
                    .task_runs
                    .iter()
                    .find(|r| r.metadata().get("id").and_then(Value::as_str) == Some(&e.run_id))
                    .ok_or("unknown archived run")?;
                runs.insert(e.run_id.clone(), run.clone());
                return Ok(());
            }
            AgentEvent::SubagentWorkerRegistered(e) => &e.run_id,
            AgentEvent::SubagentRunFinished(e) => &e.run_id,
            AgentEvent::SubagentProgressEvent(e) => &e.run_id,
            _ => return Ok(()),
        };
        let Some(mapping) = runs.get_mut(id) else {
            return Ok(());
        };
        if let PayloadMapping::Archived(lazy) = mapping {
            *mapping = lazy.materialize()?.into();
        }
        let PayloadMapping::Resident(run) = mapping else {
            unreachable!()
        };
        match event {
            AgentEvent::SubagentRunFinished(e) => {
                let finished = now();
                run.insert("status".into(), "finished".into());
                run.insert("finished_at".into(), finished.into());
                run.insert("results".into(), json!(e.results));
                let items = workers(run)?;
                for w in items.iter_mut() {
                    if active(&w["status"]) {
                        w["status"] = "cancelled".into();
                        w["finished_at"] = finished.into();
                    }
                }
                for result in &e.results {
                    let w = items
                        .iter_mut()
                        .find(|w| w["index"] == result.task_index + 1)
                        .ok_or("missing worker")?;
                    w["status"] = result.status.clone().into();
                    w["output"] = result.response.clone().into();
                    w["error"] = json!(result.error);
                }
                for w in items.iter_mut() {
                    flags(controls, id, w)?;
                }
                let indices = items.iter().map(index).collect::<Result<Vec<_>, _>>()?;
                if let Some(session) = session {
                    session
                        .lock()
                        .pending_subagent_runs
                        .entry(id.clone())
                        .or_default()
                        .insert("task".into(), Value::Object(run.clone()));
                }
                for i in indices {
                    controls.remove(&(id.clone(), i - 1));
                }
                controls.remove(&(id.clone(), -1));
            }
            AgentEvent::SubagentWorkerRegistered(e) => {
                let mut w = worker(e.task.as_ref(), e.index, &e.model_label);
                w["label"] = e.label.clone().into();
                w["role"] = e.role.clone().into();
                w["phase"] = e.phase.clone().into();
                w["prompt"] = e.prompt.clone().into();
                workers(run)?.push(w);
                controls.insert((id.clone(), e.index), e.control.clone());
            }
            AgentEvent::SubagentProgressEvent(e) => {
                let w = workers(run)?
                    .iter_mut()
                    .find(|w| w["index"] == e.index + 1)
                    .ok_or("missing worker")?;
                if !e.model_label.is_empty() {
                    w["model_label"] = e.model_label.clone().into();
                }
                w["iteration"] = w["iteration"].as_i64().unwrap_or(0).max(e.iteration).into();
                match e.kind.as_str() {
                    "queued" => w["status"] = "queued".into(),
                    "started" => {
                        w["status"] = "running".into();
                        w["started_at"] = now().into();
                    }
                    "waiting" => w["status"] = "waiting".into(),
                    "resumed" => w["status"] = "running".into(),
                    "chunk" => w["output"] = e.text.clone().into(),
                    "usage" => {
                        if let Some(usage) = &e.usage {
                            for (key, n) in usage {
                                let prev = &w["usage"][key];
                                if n.is_f64() || prev.is_f64() && n.is_number() {
                                    w["usage"][key] = (prev.as_f64().unwrap_or(0.)
                                        + n.as_f64().unwrap_or(0.))
                                    .into();
                                } else if let Some(amount) =
                                    n.as_i64().or_else(|| n.as_bool().map(i64::from))
                                {
                                    w["usage"][key] = (prev.as_i64().unwrap_or(0) + amount).into();
                                }
                            }
                        }
                    }
                    "tool_started" => {
                        let call = e.call.as_ref().ok_or("missing tool call")?;
                        w["calls"].as_array_mut().ok_or("missing worker calls")?.push(json!({"call":call,"started_at":now(),"finished_at":null,"result":null}));
                    }
                    "tool_finished" => {
                        let call = e.call.as_ref().ok_or("missing tool call")?;
                        let activity = w["calls"]
                            .as_array_mut()
                            .ok_or("missing worker calls")?
                            .iter_mut()
                            .rev()
                            .find(|a| a["call"]["id"] == call.id && a["finished_at"].is_null())
                            .ok_or("unknown active call")?;
                        activity["finished_at"] = now().into();
                        activity["elapsed_seconds"] = e.elapsed.into();
                        activity["result"] = e
                            .result
                            .as_ref()
                            .ok_or("missing tool result")?
                            .to_dict()
                            .into();
                    }
                    "done" | "error" => {
                        w["status"] = e.kind.clone().into();
                        w["finished_at"] = now().into();
                        w["elapsed_seconds"] = e.elapsed.into();
                        w["output"] = e.text.clone().into();
                    }
                    _ => {}
                }
            }
            _ => unreachable!(),
        }
        Ok(())
    }
    pub fn request_cancel(&self, run_id: &str, worker_index: Option<i64>) -> Option<bool> {
        let state = self.state.lock();
        let mapping = state.runs.get(run_id)?;
        if mapping.metadata().get("status")?.as_str()? == "finished" {
            if let Some(i) = worker_index {
                if !mapping
                    .materialize()
                    .ok()?
                    .get("workers")?
                    .as_array()?
                    .iter()
                    .any(|w| w["index"] == i)
                {
                    return None;
                }
            }
            return Some(false);
        }
        if worker_index.is_none() {
            if let Some(control) = state.controls.get(&(run_id.into(), -1)).cloned() {
                drop(state);
                return Some(control.request_cancel());
            }
        }
        let items = mapping.metadata().get("workers")?.as_array()?;
        let workers = items
            .iter()
            .filter(|w| worker_index.is_none_or(|i| w["index"] == i))
            .collect::<Vec<_>>();
        if workers.is_empty() && worker_index.is_some() {
            return None;
        }
        let targets = workers
            .into_iter()
            .filter(|w| active(&w["status"]))
            .filter_map(|w| {
                state
                    .controls
                    .get(&(run_id.into(), index(w).ok()? - 1))
                    .cloned()
            })
            .collect::<Vec<_>>();
        drop(state);
        let mut requested = false;
        for control in targets {
            requested = control.request_cancel() || requested;
        }
        Some(requested)
    }
    pub fn snapshots(
        &self,
        run_id: Option<&str>,
        include_finished: bool,
    ) -> Result<Vec<JsonMap>, String> {
        let state = self.state.lock();
        let mut runs = vec![];
        for (id, mapping) in &state.runs {
            if run_id.is_some_and(|target| id != target) {
                continue;
            }
            if run_id.is_none()
                && !include_finished
                && mapping.metadata().get("status").and_then(Value::as_str) != Some("running")
            {
                continue;
            }
            let mut run = mapping.materialize()?;
            let running = run.get("status").and_then(Value::as_str) == Some("running");
            let mut phases: IndexMap<String, Vec<(i64, String)>> = IndexMap::new();
            for w in workers(&mut run)? {
                if running {
                    flags(&state.controls, id, w)?;
                }
                let phase = w["phase"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .unwrap_or("default");
                phases
                    .entry(phase.into())
                    .or_default()
                    .push((index(w)?, w["status"].as_str().unwrap_or("").into()));
            }
            let phases=phases.into_iter().map(|(name,items)|{
                let has=|statuses:&[&str]|items.iter().any(|(_,s)|statuses.contains(&s.as_str()));
                let status=if has(&["running","queued","waiting"]){"running"}else if has(&["pending"]){"pending"}else if has(&["error","failed","cancelled"]){"failed"}else{"finished"};
                json!({"name":name,"status":status,"workers":items.iter().map(|(i,_)|i).collect::<Vec<_>>()})
            }).collect::<Vec<_>>();
            run.insert("phases".into(), phases.into());
            runs.push(run);
        }
        Ok(runs)
    }
}
impl EventSink for SubagentActivity {
    fn emit(&self, event: &AgentEvent) {
        if let Err(error) = self.try_emit(event) {
            panic!("subagent activity: {error}")
        }
    }
}
impl SubagentActivity {
    /// Inspect run metadata without materializing archived payloads.
    pub fn run_metadata(&self, id: &str) -> Option<(bool, JsonMap)> {
        self.state.lock().runs.get(id).map(|run| {
            (
                matches!(run, PayloadMapping::Archived(_)),
                run.metadata().clone(),
            )
        })
    }
    pub fn control_count(&self) -> usize {
        self.state.lock().controls.len()
    }
}
