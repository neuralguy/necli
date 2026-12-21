use super::event_mirror::{task_tool_entry, tool_emoji};
use crate::{
    application::sessions::{service::SharedSession, session::Session},
    core::{
        models::{
            archive::ArchiveReference,
            events::AgentEvent,
            usage::{cache_read_part, usage_parts},
        },
        ports::{cancellation::SubagentControlPort, settings::SettingsPort},
    },
    infrastructure::tools::runtime::background::monotonic,
    interfaces::shared::localization::Localization,
};
use indexmap::IndexMap;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashSet, sync::Arc};

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct TelegramSubagentUsage {
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
    pub cost: f64,
}
impl TelegramSubagentUsage {
    pub fn from_session(session: &Session) -> Self {
        Self {
            input_tokens: session.subagent_input_tokens,
            output_tokens: session.subagent_output_tokens,
            cache_read_tokens: session.subagent_cache_read_tokens,
            cost: session.subagent_cost(),
        }
    }
    pub fn since(&self, start: Self) -> Self {
        Self {
            input_tokens: self.input_tokens - start.input_tokens,
            output_tokens: self.output_tokens - start.output_tokens,
            cache_read_tokens: self.cache_read_tokens - start.cache_read_tokens,
            cost: (self.cost - start.cost).max(0.),
        }
    }
}
#[derive(Clone, Debug)]
pub struct TelegramWorkingRound {
    pub started_at: f64,
    pub ended_at: Option<f64>,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
    pub started_cost: f64,
    pub ended_cost: Option<f64>,
    pub started_subagent_usage: TelegramSubagentUsage,
    pub ended_subagent_usage: Option<TelegramSubagentUsage>,
    pub ai_requests: i64,
    pub call_count: i64,
    pub waiting: bool,
    last_request_index: Option<i64>,
    pub accounted_usage: HashSet<i64>,
}
impl Default for TelegramWorkingRound {
    fn default() -> Self {
        Self {
            started_at: monotonic(),
            ended_at: None,
            input_tokens: 0,
            output_tokens: 0,
            cache_read_tokens: 0,
            started_cost: 0.,
            ended_cost: None,
            started_subagent_usage: Default::default(),
            ended_subagent_usage: None,
            ai_requests: 0,
            call_count: 0,
            waiting: false,
            last_request_index: None,
            accounted_usage: HashSet::new(),
        }
    }
}
impl TelegramWorkingRound {
    pub fn elapsed(&self) -> f64 {
        self.ended_at.unwrap_or_else(monotonic) - self.started_at
    }
}
#[derive(Clone)]
pub struct TelegramSubagentBuffer {
    pub index: i64,
    pub label: String,
    pub prompt: String,
    pub control: Option<Arc<dyn SubagentControlPort>>,
    pub status: String,
    pub elapsed: f64,
    pub started_at: Option<f64>,
    pub model_label: String,
    pub requests: i64,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
    pub call_count: i64,
    pub failed_calls: i64,
    pub error: String,
    pub streaming_text: String,
    pub response_history: IndexMap<i64, String>,
    pub tool_events: Vec<TelegramSubagentToolEvent>,
    pub phase: String,
    pub phase_index: i64,
    pub iteration: i64,
    pub accounted_usage: HashSet<i64>,
    pub archive_reference: Option<ArchiveReference>,
}
impl Default for TelegramSubagentBuffer {
    fn default() -> Self {
        Self {
            index: 0,
            label: String::new(),
            prompt: String::new(),
            control: None,
            status: "queued".into(),
            elapsed: 0.,
            started_at: None,
            model_label: String::new(),
            requests: 0,
            input_tokens: 0,
            output_tokens: 0,
            cache_read_tokens: 0,
            call_count: 0,
            failed_calls: 0,
            error: String::new(),
            streaming_text: String::new(),
            response_history: IndexMap::new(),
            tool_events: vec![],
            phase: String::new(),
            phase_index: 0,
            iteration: 0,
            accounted_usage: HashSet::new(),
            archive_reference: None,
        }
    }
}
impl TelegramSubagentBuffer {
    /// Completed workers fetch heavy fields lazily from the inspection archive.
    fn archived<T: DeserializeOwned + Clone>(&self, key: &str, current: &T) -> Result<T, String> {
        let Some(reference) = &self.archive_reference else {
            return Ok(current.clone());
        };
        let payload = reference
            .load()?
            .remove(key)
            .ok_or_else(|| key.to_string())?;
        serde_json::from_value(payload).map_err(|e| e.to_string())
    }
    pub fn prompt(&self) -> Result<String, String> {
        self.archived("prompt", &self.prompt)
    }
    pub fn streaming_text(&self) -> Result<String, String> {
        self.archived("streaming_text", &self.streaming_text)
    }
    pub fn error(&self) -> Result<String, String> {
        self.archived("error", &self.error)
    }
    pub fn response_history(&self) -> Result<IndexMap<i64, String>, String> {
        self.archived("response_history", &self.response_history)
    }
    pub fn tool_events(&self) -> Result<Vec<TelegramSubagentToolEvent>, String> {
        self.archived("tool_events", &self.tool_events)
    }
    pub fn terminal(&self) -> bool {
        matches!(
            self.status.as_str(),
            "done" | "error" | "cancelled" | "skipped"
        )
    }
    pub fn total_tokens(&self) -> i64 {
        self.input_tokens + self.output_tokens
    }
    pub fn duration(&self) -> f64 {
        self.started_at
            .filter(|_| !self.terminal())
            .map_or(self.elapsed, |start| monotonic() - start)
    }
    pub fn remember_response(&mut self, iteration: i64, text: String) {
        self.response_history.insert(iteration, text);
        while self.response_history.len() > 32 {
            let min = *self.response_history.keys().min().unwrap();
            self.response_history.shift_remove(&min);
        }
    }
    fn payload(&self) -> Result<Value, String> {
        Ok(
            json!({"prompt":self.prompt()?,"streaming_text":self.streaming_text()?,"response_history":self.response_history()?,"error":self.error()?,"tool_events":self.tool_events()?}),
        )
    }
}
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq)]
pub struct TelegramSubagentToolEvent {
    pub status: String,
    pub command: String,
    pub entry: String,
}
#[derive(Clone)]
pub struct TelegramWorkflowPhase {
    pub started_at: f64,
    pub ended_at: Option<f64>,
}
impl TelegramWorkflowPhase {
    pub fn elapsed(&self) -> f64 {
        self.ended_at.unwrap_or_else(monotonic) - self.started_at
    }
}
#[derive(Clone)]
pub struct TelegramSubagentRun {
    pub name: String,
    pub buffers: Vec<TelegramSubagentBuffer>,
    pub phased: bool,
    pub status: String,
    pub error: String,
    pub phases: IndexMap<i64, TelegramWorkflowPhase>,
    pub started_at: f64,
    pub ended_at: Option<f64>,
    pub run_control: Option<Arc<dyn SubagentControlPort>>,
}
impl Default for TelegramSubagentRun {
    fn default() -> Self {
        Self {
            name: String::new(),
            buffers: vec![],
            phased: false,
            status: "running".into(),
            error: String::new(),
            phases: IndexMap::new(),
            started_at: monotonic(),
            ended_at: None,
            run_control: None,
        }
    }
}
impl TelegramSubagentRun {
    pub fn running(&self) -> bool {
        self.status == "running"
    }
    pub fn elapsed(&self) -> f64 {
        self.ended_at.unwrap_or_else(monotonic) - self.started_at
    }
    pub fn cancel_all(&self) {
        if let Some(control) = &self.run_control {
            control.request_cancel();
            return;
        }
        for buffer in &self.buffers {
            if let Some(control) = &buffer.control {
                control.request_cancel();
            }
        }
    }
}
pub type CurrentSession = Arc<dyn Fn() -> Option<SharedSession> + Send + Sync>;
#[derive(Default)]
pub struct TelegramProjection {
    pub current_session: Option<CurrentSession>,
    pub settings: Option<Arc<dyn SettingsPort>>,
    _round_session_id: Option<String>,
    _routed_provider: Option<(SharedSession, String, String)>,
    _working: Option<TelegramWorkingRound>,
    pub subagent_runs: IndexMap<String, TelegramSubagentRun>,
}
impl TelegramProjection {
    pub fn new(
        current_session: Option<CurrentSession>,
        settings: Option<Arc<dyn SettingsPort>>,
    ) -> Self {
        Self {
            current_session,
            settings,
            ..Default::default()
        }
    }
    fn session(&self) -> Option<SharedSession> {
        self.current_session.as_ref().and_then(|current| current())
    }
    fn _session_id(&self) -> Option<String> {
        self.session().map(|session| session.lock().id.clone())
    }
    pub fn working(&self) -> Option<&TelegramWorkingRound> {
        if self._round_session_id == self._session_id() {
            self._working.as_ref()
        } else {
            None
        }
    }
    pub fn routed_provider(&self, session: Option<&SharedSession>, router_id: &str) -> &str {
        if let Some((s, router, id)) = &self._routed_provider {
            if session.is_some_and(|session| Arc::ptr_eq(s, session)) && router == router_id {
                return id;
            }
        }
        ""
    }
    pub fn reset_round(&mut self) {
        self._working = None
    }
    pub fn emit(&mut self, event: &AgentEvent) -> Result<(), String> {
        match event {
            AgentEvent::RoundProgressEvent(event) => {
                if event.kind == "model"
                    && !event.router_id.is_empty()
                    && !event.provider_id.is_empty()
                {
                    if let Some(session) = self.session() {
                        self._routed_provider =
                            Some((session, event.router_id.clone(), event.provider_id.clone()))
                    }
                }
                if event.kind == "start" || event.kind == "continue" && self.working().is_none() {
                    let mut working = TelegramWorkingRound::default();
                    if let Some(session) = self.session() {
                        let session = session.lock();
                        working.started_cost = session.agent_cost()?;
                        working.started_subagent_usage =
                            TelegramSubagentUsage::from_session(&session);
                    }
                    self._working = Some(working);
                    self._round_session_id = self._session_id();
                }
                if self._round_session_id != self._session_id() {
                    return Ok(());
                }
                let Some(working) = &mut self._working else {
                    return Ok(());
                };
                match event.kind.as_str() {
                    "start" | "continue" => {
                        if working.waiting {
                            working.accounted_usage.clear();
                            working.last_request_index = None;
                            working.waiting = false;
                        }

                        if working.last_request_index != Some(event.index) {
                            working.last_request_index = Some(event.index);
                            working.ai_requests += 1;
                        }
                    }
                    "usage" if working.accounted_usage.insert(event.index) => {
                        let (input, output) = usage_parts(event.usage.as_ref());
                        working.input_tokens += input;
                        working.output_tokens += output;
                        working.cache_read_tokens += cache_read_part(event.usage.as_ref());
                    }
                    "calls" => working.call_count += event.names.len() as i64,
                    "waiting" => working.waiting = true,
                    "finish" if working.ended_at.is_none() => {
                        working.ended_at = Some(monotonic());
                        working.waiting = false;
                        if let Some(session) =
                            self.current_session.as_ref().and_then(|current| current())
                        {
                            let session = session.lock();
                            working.ended_cost = Some(session.agent_cost()?);
                            working.ended_subagent_usage =
                                Some(TelegramSubagentUsage::from_session(&session))
                        }
                    }
                    _ => {}
                }
            }
            AgentEvent::SubagentRunStarted(event) => {
                let mut buffers = vec![];
                for (index, task) in event.tasks.iter().enumerate() {
                    buffers.push(TelegramSubagentBuffer {
                        index: index as i64,
                        label: task
                            .label
                            .as_ref()
                            .filter(|s| !s.is_empty())
                            .unwrap_or(&task.role)
                            .clone(),
                        prompt: task.prompt.clone(),
                        control: Some(
                            event
                                .controls
                                .get(index)
                                .ok_or("missing worker control")?
                                .clone(),
                        ),
                        phase: task.phase.clone().unwrap_or_default(),
                        phase_index: task.phase_index,
                        model_label: event
                            .model_labels
                            .get(index)
                            .ok_or("missing model label")?
                            .clone(),
                        ..Default::default()
                    });
                }
                self.subagent_runs.insert(
                    event.run_id.clone(),
                    TelegramSubagentRun {
                        name: event.name.clone(),
                        buffers,
                        phased: event.phased,
                        run_control: event.run_control.clone(),
                        ..Default::default()
                    },
                );
            }
            AgentEvent::WorkflowPhaseChanged(event) => {
                let run = self
                    .subagent_runs
                    .get_mut(&event.run_id)
                    .ok_or(&event.run_id)?;
                if event.active {
                    run.phases.insert(
                        event.index,
                        TelegramWorkflowPhase {
                            started_at: monotonic(),
                            ended_at: None,
                        },
                    );
                } else if let Some(phase) = run.phases.get_mut(&event.index) {
                    phase.ended_at = Some(monotonic());
                }
            }
            AgentEvent::SubagentWorkerRegistered(event) => {
                if let Some(run) = self
                    .subagent_runs
                    .get_mut(&event.run_id)
                    .filter(|r| event.index == r.buffers.len() as i64)
                {
                    run.buffers.push(TelegramSubagentBuffer {
                        index: event.index,
                        label: if event.label.is_empty() {
                            event.role.clone()
                        } else {
                            event.label.clone()
                        },
                        prompt: event.prompt.clone(),
                        control: Some(event.control.clone()),
                        phase: event.phase.clone(),
                        phase_index: event.task.as_ref().map_or(0, |t| t.phase_index),
                        model_label: event.model_label.clone(),
                        ..Default::default()
                    });
                }
            }
            AgentEvent::SubagentProgressEvent(event) => {
                let run = self
                    .subagent_runs
                    .get_mut(&event.run_id)
                    .ok_or(&event.run_id)?;
                let buffer = run
                    .buffers
                    .get_mut(event.index as usize)
                    .ok_or("invalid worker index")?;
                if !event.model_label.is_empty() {
                    buffer.model_label = event.model_label.clone()
                }
                match event.kind.as_str() {
                    "usage" if buffer.accounted_usage.insert(event.iteration) => {
                        buffer.requests = buffer.requests.max(event.iteration + 1);
                        let (input, output) = usage_parts(event.usage.as_ref());
                        buffer.input_tokens += input;
                        buffer.output_tokens += output;
                        buffer.cache_read_tokens += cache_read_part(event.usage.as_ref());
                    }
                    "queued" => buffer.status = "queued".into(),
                    "started" | "resumed" => {
                        buffer.status = "starting".into();
                        buffer.started_at.get_or_insert_with(monotonic);
                    }
                    "waiting" => buffer.status = "waiting".into(),
                    "iteration" => {
                        let streaming = buffer.streaming_text()?;
                        if !streaming.trim().is_empty() {
                            buffer.remember_response(
                                buffer.iteration,
                                streaming
                                    .chars()
                                    .skip(streaming.chars().count().saturating_sub(12000))
                                    .collect(),
                            )
                        }
                        buffer.iteration = event.iteration;
                        buffer.requests = buffer.requests.max(event.iteration + 1);
                        buffer.streaming_text.clear();
                        buffer.status = "starting".into();
                    }
                    "chunk" => {
                        buffer.status = "streaming".into();
                        buffer.streaming_text = event.text.clone()
                    }
                    "done" => {
                        buffer.status = "done".into();
                        buffer.elapsed = event.elapsed;
                        buffer.streaming_text = event.text.clone();
                        buffer.remember_response(event.iteration, event.text.clone())
                    }
                    "error" => {
                        buffer.status = "error".into();
                        buffer.elapsed = event.elapsed;
                        buffer.error = event.text.clone()
                    }
                    "tool_started" => {
                        buffer.status = "tools".into();
                        buffer.call_count += 1;
                        let call = event.call.as_ref().ok_or("missing tool call")?;
                        let icon = tool_emoji(&call.tool_name, Some(call));
                        buffer.tool_events.push(TelegramSubagentToolEvent {
                            status: "running".into(),
                            command: call.command.clone(),
                            entry: format!("{icon} {} …", call.tool_name),
                        });
                        buffer
                            .tool_events
                            .drain(..buffer.tool_events.len().saturating_sub(120));
                    }
                    "tool_finished" => {
                        let tool = buffer.tool_events.last_mut().ok_or("missing tool event")?;
                        let result = event.result.as_ref().ok_or("missing tool result")?;
                        let l = self.settings.as_deref().map(Localization::new);
                        tool.entry = task_tool_entry(event.call.as_ref(), result, l.as_ref());
                        if result.status == "ok" {
                            tool.status = "done".into()
                        } else {
                            tool.status = "error".into();
                            buffer.failed_calls += 1
                        }
                    }
                    _ => {}
                }
            }
            AgentEvent::SubagentRunFinished(event) => {
                let run = self
                    .subagent_runs
                    .get_mut(&event.run_id)
                    .ok_or(&event.run_id)?;
                for result in &event.results {
                    let buffer = run
                        .buffers
                        .get_mut(result.task_index as usize)
                        .ok_or("invalid worker index")?;
                    buffer.status = match result.status.as_str() {
                        "skipped" | "cancelled" => result.status.clone(),
                        "ok" if result.error.as_deref().is_none_or(str::is_empty) => "done".into(),
                        _ => "error".into(),
                    };
                    buffer.error = result.error.clone().unwrap_or_default();
                    buffer.streaming_text = result.response.clone();
                    buffer.elapsed = result.elapsed;
                    buffer.requests = buffer.requests.max(result.iterations);
                    buffer.remember_response(result.iterations, result.response.clone());
                }
                run.status = event.status.clone();
                if run.status == "ok"
                    && !run.phased
                    && run.buffers.iter().any(|b| b.status == "error")
                {
                    run.status = "error".into()
                }
                run.error = event.error.clone();
                run.ended_at = Some(monotonic());
                if let Some((_, phase)) = run.phases.last_mut() {
                    phase.ended_at = phase.ended_at.or(run.ended_at);
                }
                run.run_control = None;
                for buffer in &mut run.buffers {
                    if !buffer.terminal() {
                        buffer.elapsed = buffer.duration();
                        buffer.status = "cancelled".into()
                    }
                    buffer.control = None;
                }
                if let Some(session) = self.current_session.as_ref().and_then(|current| current()) {
                    let buffers = run
                        .buffers
                        .iter()
                        .map(TelegramSubagentBuffer::payload)
                        .collect::<Result<Vec<_>, _>>()?;
                    session
                        .lock()
                        .pending_subagent_runs
                        .entry(event.run_id.clone())
                        .or_default()
                        .insert("telegram".into(), Value::Array(buffers));
                }
            }
            AgentEvent::SubagentRunArchiveCompleted(event) if !event.telegram.is_empty() => {
                let run = self
                    .subagent_runs
                    .get_mut(&event.run_id)
                    .ok_or(&event.run_id)?;
                for (buffer, reference) in run.buffers.iter_mut().zip(&event.telegram) {
                    buffer.prompt = String::new();
                    buffer.streaming_text = String::new();
                    buffer.response_history = IndexMap::new();
                    buffer.error = String::new();
                    buffer.tool_events = vec![];
                    buffer.archive_reference = Some(reference.clone());
                }
                if run.buffers.len() != event.telegram.len() {
                    return Err("archive buffer count differs from run".into());
                }
            }
            _ => {}
        }
        Ok(())
    }
}
