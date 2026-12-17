use super::{
    service::SharedSession,
    session::{now, Session},
    transcript::serialize_tool_result,
};
use crate::core::{
    models::{
        events::AgentEvent,
        primitives::JsonMap,
        tools::{ToolCall, ToolResult},
        usage::{cache_read_part, usage_parts},
    },
    ports::events::EventSink,
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::Arc, time::Instant};
use uuid::Uuid;

pub type SaveSession = Arc<dyn Fn(&mut Session) -> Result<(), String> + Send + Sync>;
pub type AppendEvent = Arc<dyn Fn(&mut Session, JsonMap) -> Result<(), String> + Send + Sync>;

#[derive(Default)]
struct State {
    session: Option<SharedSession>,
    text: String,
    reasoning: String,
    model: String,
    last_stream_save: Option<Instant>,
    response_id: String,
    response_completed: bool,
    worker_models: HashMap<String, Vec<String>>,
}
impl State {
    fn stream(&self, timestamp: f64) -> Value {
        json!({"kind":"stream","id":self.response_id,"text":self.text,"reasoning":self.reasoning,"model":self.model,"timestamp":timestamp})
    }
}
/// Persist execution boundaries and bounded live response checkpoints.
#[derive(Default)]
pub struct TypedEventRecorder {
    clock: Option<Arc<dyn Fn() -> Instant + Send + Sync>>,
    wall_clock: Option<Arc<dyn Fn() -> f64 + Send + Sync>>,
    state: Mutex<State>,
    save_session: Option<SaveSession>,
    append_event: Option<AppendEvent>,
}
impl TypedEventRecorder {
    pub fn new(
        session: Option<SharedSession>,
        save_session: Option<SaveSession>,
        append_event: Option<AppendEvent>,
    ) -> Self {
        Self {
            state: Mutex::new(State {
                session,
                response_id: Uuid::new_v4().simple().to_string(),
                ..Default::default()
            }),
            save_session,
            append_event,
            clock: None,
            wall_clock: None,
        }
    }
    /// Inject an owner-local monotonic clock without changing global time.
    pub fn with_clock(mut self, clock: Arc<dyn Fn() -> Instant + Send + Sync>) -> Self {
        self.clock = Some(clock);
        self
    }
    fn monotonic(&self) -> Instant {
        self.clock
            .as_ref()
            .map_or_else(Instant::now, |clock| clock())
    }
    /// Inject a clock for journal timestamp ordering in isolated tests.
    pub fn with_wall_clock(mut self, clock: Arc<dyn Fn() -> f64 + Send + Sync>) -> Self {
        self.wall_clock = Some(clock);
        self
    }
    fn now(&self) -> f64 {
        self.wall_clock.as_ref().map_or_else(now, |clock| clock())
    }
    pub fn replace_session(&self, session: SharedSession) {
        let mut state = self.state.lock();
        state.session = Some(session);
        state.text.clear();
        state.reasoning.clear();
        state.worker_models.clear();
    }
    pub fn try_emit(&self, event: &AgentEvent) -> Result<(), String> {
        let mut state = self.state.lock();
        let Some(session) = state.session.clone() else {
            return Ok(());
        };
        if matches!(event, AgentEvent::HistoryArchived(_)) {
            state.text.clear();
            state.reasoning.clear();
            return Ok(());
        }
        if let Some(append) = &self.append_event {
            match event {
                AgentEvent::StreamLifecycleEvent(e) if e.kind == "started" => {
                    state.model = e.model.clone();
                    state.text.clear();
                    state.reasoning.clear();
                    state.last_stream_save = Some(self.monotonic());
                    state.response_id = Uuid::new_v4().simple().to_string();
                    state.response_completed = false;
                }
                AgentEvent::StreamChunkReceived(_) | AgentEvent::ModelResponseReceived(_) => {
                    let response = match event {
                        AgentEvent::ModelResponseReceived(e) => {
                            if e.recorded {
                                return Ok(());
                            }
                            state.text = e.text.clone();
                            state.reasoning = e.reasoning.clone();
                            Some(e)
                        }
                        AgentEvent::StreamChunkReceived(e) => {
                            match e.kind.as_str() {
                                "text" | "finish" => state.text = e.text.clone(),
                                "reasoning" => state.reasoning = e.text.clone(),
                                _ => {}
                            }
                            None
                        }
                        _ => unreachable!(),
                    };
                    let at = self.monotonic();
                    if response.is_some()
                        || (!state.response_completed
                            && state
                                .last_stream_save
                                .is_none_or(|last| at.duration_since(last).as_secs() >= 10))
                    {
                        let mut record = state.stream(self.now());
                        if let Some(e) = response.filter(|e| !e.cancelled) {
                            state.response_completed = true;
                            record["kind"] = "response".into();
                            record["calls"] = json!(e.calls);
                            let (input, output) = usage_parts(e.usage.as_ref());
                            record["usage"] = json!({"input":input,"output":output,"cache_read":cache_read_part(e.usage.as_ref())});
                        }
                        append(&mut session.lock(), record.as_object().unwrap().clone())?;
                        state.last_stream_save = Some(at);
                    }
                }
                AgentEvent::ToolCheckpoint(e) => {
                    let mut record = json!({"kind":"tool_started","call":{"id":e.call.id,"name":e.call.tool_name,"args":e.call.args},"timestamp":self.now()});
                    if let Some(result) = &e.result {
                        record["kind"] = "tool_finished".into();
                        record["result"] = Value::Object(serialize_tool_result(result));
                        record["result"]["source_call_id"] = e.call.id.clone().into();
                    } else if !state.response_completed
                        && (!state.text.is_empty() || !state.reasoning.is_empty())
                    {
                        append(
                            &mut session.lock(),
                            state.stream(self.now()).as_object().unwrap().clone(),
                        )?;
                    }
                    append(&mut session.lock(), record.as_object().unwrap().clone())?;
                }
                _ => {}
            }
        }
        let e = match event {
            AgentEvent::BackgroundJobEvent(e) => {
                let job = &e.job;
                if e.kind != "updated"
                    || job.status == "running"
                    || job.delivered
                    || !job.deliver_result
                {
                    return Ok(());
                }
                let status = if job.status == "done" { "ok" } else { "error" };
                let mut s = session.lock();
                s.add_background_result(
                    &ToolCall {
                        id: job.source_tool_call_id.clone(),
                        command: job.command.clone(),
                        tool_name: "shell".into(),
                        args: json!({"command":job.command,"background":true})
                            .as_object()
                            .unwrap()
                            .clone(),
                    },
                    &ToolResult {
                        name: "shell".into(),
                        status: status.into(),
                        output: job.output.clone(),
                        command: job.command.clone(),
                        exit_code: job.exit_code,
                        elapsed: (job.finished_at - job.started_at).max(0.),
                        source_call_id: job.source_tool_call_id.clone(),
                        ..Default::default()
                    },
                )?;
                if let Some(save) = &self.save_session {
                    save(&mut s)?
                }
                return Ok(());
            }
            AgentEvent::SubagentRunStarted(e) => {
                state
                    .worker_models
                    .insert(e.run_id.clone(), e.model_labels.clone());
                return Ok(());
            }
            AgentEvent::SubagentWorkerRegistered(e) => {
                state
                    .worker_models
                    .get_mut(&e.run_id)
                    .ok_or("unknown run_id")?
                    .push(e.model_label.clone());
                return Ok(());
            }
            AgentEvent::SubagentRunFinished(e) => {
                state.worker_models.remove(&e.run_id);
                return Ok(());
            }
            AgentEvent::SubagentProgressEvent(e)
                if matches!(e.kind.as_str(), "usage" | "tool_started" | "tool_finished") =>
            {
                e
            }
            _ => return Ok(()),
        };
        let mut record = json!({"kind":format!("subagent_{}",e.kind),"run_id":e.run_id,"index":e.index,"model":e.model_label});
        let mut session = session.lock();
        let worker = session.subagent_activity.iter().find(|w| {
            let d = w.metadata();
            d.get("run_id").and_then(Value::as_str) == Some(&e.run_id)
                && d.get("index").and_then(Value::as_i64) == Some(e.index)
        });
        if e.kind == "usage" {
            if e.iteration
                <= worker
                    .and_then(|w| w.metadata().get("usage_sequence"))
                    .and_then(Value::as_i64)
                    .unwrap_or(-1)
            {
                return Ok(());
            }
            if e.model_label.is_empty() {
                record["model"] = if let Some(models) = state.worker_models.get(&e.run_id) {
                    let i = if e.index < 0 {
                        models.len() as i64 + e.index
                    } else {
                        e.index
                    };
                    models
                        .get(i as usize)
                        .ok_or("worker index out of range")?
                        .clone()
                        .into()
                } else {
                    worker
                        .and_then(|w| w.metadata().get("model"))
                        .cloned()
                        .unwrap_or_else(|| "".into())
                };
            }
            let (input, output) = usage_parts(e.usage.as_ref());
            record["usage"] = json!({"input_tokens":input,"output_tokens":output,"cache_read_tokens":cache_read_part(e.usage.as_ref())});
            record["timestamp"] = self.now().into();
            record["iteration"] = e.iteration.into();
        } else {
            let call = e.call.as_ref().ok_or("missing subagent call")?;
            if e.kind == "tool_started" {
                record["call"] = json!({"id":call.id,"name":call.tool_name,"args":call.args,"started_at":self.now(),"finished_at":null,"result":null});
            } else {
                let worker = worker.ok_or("unknown worker")?.materialize()?;
                let calls = worker
                    .get("calls")
                    .and_then(Value::as_array)
                    .ok_or("missing worker calls")?;
                let index = calls
                    .iter()
                    .rposition(|c| c["id"] == call.id && c["finished_at"].is_null())
                    .ok_or("unknown active call")?;
                record["call_index"] = index.into();
                record["finished_at"] = self.now().into();
                record["completion_order"] = session
                    .subagent_activity
                    .iter()
                    .filter_map(|w| w.metadata().get("completed_calls")?.as_i64())
                    .try_fold(0i64, i64::checked_add)
                    .ok_or("completed call count exceeds supported range")?
                    .into();
                record["result"] =
                    serialize_tool_result(e.result.as_ref().ok_or("missing subagent result")?)
                        .into();
            }
        }
        let record = record.as_object().unwrap();
        if let Some(append) = &self.append_event {
            append(&mut session, record.clone())
        } else {
            session.apply_subagent_progress(record)
        }
    }
}
impl EventSink for TypedEventRecorder {
    fn emit(&self, event: &AgentEvent) {
        if let Err(error) = self.try_emit(event) {
            panic!("event recording failed: {error}")
        }
    }
}
