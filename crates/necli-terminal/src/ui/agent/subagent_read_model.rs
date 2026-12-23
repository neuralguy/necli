//! Pure live and archived execution data for a single CLI worker.
pub use crate::core::ports::cancellation::SubagentControlPort as SubagentControlProtocol;
use crate::{
    core::{
        model_mapper::value_text,
        models::{
            archive::ArchiveReference,
            effects::ResourceEffect,
            primitives::JsonMap,
            usage::{cache_read_part, int_value},
        },
    },
    infrastructure::tools::runtime::background::monotonic,
};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::Arc;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolEvent {
    pub tool_name: String,
    pub command: String,
    pub emoji: String,
    pub status: String,
    pub elapsed: f64,
    pub iteration: i64,
    pub output: String,
    pub full_output: String,
    pub arguments: Option<JsonMap>,
}
impl Default for ToolEvent {
    fn default() -> Self {
        Self {
            tool_name: String::new(),
            command: String::new(),
            emoji: String::new(),
            status: "running".into(),
            elapsed: 0.,
            iteration: 0,
            output: String::new(),
            full_output: String::new(),
            arguments: None,
        }
    }
}
pub const MAX_TOOL_EVENTS: usize = 120;
pub const MAX_TOOL_OUTPUT_CHARS: usize = 8192;
pub const MAX_RESPONSE_HISTORY: usize = 32;
pub const MAX_RESPONSE_CHARS: usize = 12000;
pub fn _bounded_response(text: &str) -> String {
    match text.char_indices().rev().nth(MAX_RESPONSE_CHARS) {
        None => text.to_owned(),
        Some((i, c)) => format!("[earlier text truncated]\n{}", &text[i + c.len_utf8()..]),
    }
}
pub type ChangeCallback = Arc<dyn Fn() + Send + Sync>;
pub type CancelCallback = Arc<dyn Fn(bool) + Send + Sync>;

#[derive(Clone)]
pub struct SubagentBuffer {
    pub archive_reference: Option<ArchiveReference>,
    pub index: i64,
    pub prompt: String,
    pub model_label: String,
    pub preset: String,
    pub role: String,
    pub depends_on: Vec<i64>,
    pub phase: String,
    pub label: String,
    pub streaming_text: String,
    pub response_history: IndexMap<i64, String>,
    pub tool_events: Vec<ToolEvent>,
    pub tool_calls: i64,
    pub iteration: i64,
    pub revision: u64,
    _on_change: Option<ChangeCallback>,
    pub control: Option<Arc<dyn SubagentControlProtocol>>,
    pub status: String,
    pub error: Option<String>,
    pub activity_start_time: Option<f64>,
    pub activity_end_time: Option<f64>,
    pub files_changed: i64,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub total_tokens: i64,
    pub cache_read_tokens: i64,
}
impl Default for SubagentBuffer {
    fn default() -> Self {
        Self::new(0, "")
    }
}
impl SubagentBuffer {
    pub fn new(index: i64, prompt: impl Into<String>) -> Self {
        Self {
            archive_reference: None,
            index,
            prompt: prompt.into(),
            model_label: String::new(),
            preset: String::new(),
            role: String::new(),
            depends_on: vec![],
            phase: String::new(),
            label: String::new(),
            streaming_text: String::new(),
            response_history: IndexMap::new(),
            tool_events: vec![],
            tool_calls: 0,
            iteration: 0,
            revision: 0,
            _on_change: None,
            control: None,
            status: "queued".into(),
            error: None,
            activity_start_time: None,
            activity_end_time: None,
            files_changed: 0,
            input_tokens: 0,
            output_tokens: 0,
            total_tokens: 0,
            cache_read_tokens: 0,
        }
    }
    /// Read a completed payload without copying it back into the live buffer.
    pub fn materialize(&self) -> Result<std::borrow::Cow<'_, Self>, String> {
        match &self.archive_reference {
            Some(reference) => Ok(std::borrow::Cow::Owned(Self::from_dict(
                &reference.load()?,
            )?)),
            None => Ok(std::borrow::Cow::Borrowed(self)),
        }
    }
    pub fn archive(&mut self, reference: ArchiveReference) {
        self.prompt = String::new();
        self.streaming_text = String::new();
        self.response_history = IndexMap::new();
        self.tool_events = vec![];
        self.error = None;
        self.control = None;
        self.revision += 1;
        self.archive_reference = Some(reference);
    }
    pub fn to_dict(&self) -> Result<JsonMap, String> {
        if let Some(reference) = &self.archive_reference {
            return reference.load();
        }
        let start = self.tool_events.len().saturating_sub(MAX_TOOL_EVENTS);
        let events = self.tool_events[start..]
            .iter()
            .map(|event| {
                let mut event = event.clone();
                if !event.full_output.is_empty() {
                    event.output.clone_from(&event.full_output);
                }
                event
            })
            .collect::<Vec<_>>();
        Ok(json!({
            "index":self.index,"prompt":self.prompt,"model_label":self.model_label,"preset":self.preset,
            "depends_on":self.depends_on,"phase":self.phase,"label":self.label,"role":self.role,
            "streaming_text":self.streaming_text,"response_history":self.response_history,"tool_events":events,
            "tool_calls":self.tool_calls,"iteration":self.iteration,"status":self.status,"error":self.error,
            "elapsed":self.elapsed(),"files_changed":self.files_changed,"input_tokens":self.input_tokens,
            "output_tokens":self.output_tokens,"total_tokens":self.total_tokens,"cache_read_tokens":self.cache_read_tokens,
        }).as_object().unwrap().clone())
    }
    pub fn from_dict(data: &JsonMap) -> Result<Self, String> {
        let text = |k: &str| data.get(k).map(value_text).unwrap_or_default();
        let number = |k: &str| data.get(k).and_then(int_value).unwrap_or_default();
        let index = data
            .get("index")
            .and_then(int_value)
            .ok_or("Missing or invalid buffer index")?;
        let mut b = Self::new(
            index,
            value_text(data.get("prompt").ok_or("Missing buffer prompt")?),
        );
        b.model_label = text("model_label");
        b.preset = text("preset");
        b.role = text("role");
        b.depends_on = data
            .get("depends_on")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(int_value)
            .collect();
        b.phase = text("phase");
        b.label = text("label");
        b.streaming_text = text("streaming_text");
        if let Some(history) = data.get("response_history").and_then(Value::as_object) {
            for (key, value) in history
                .iter()
                .skip(history.len().saturating_sub(MAX_RESPONSE_HISTORY))
            {
                let key = key
                    .parse()
                    .map_err(|_| format!("Invalid iteration: {key}"))?;
                b.response_history
                    .insert(key, _bounded_response(&value_text(value)));
            }
        }
        let events = data
            .get("tool_events")
            .and_then(Value::as_array)
            .map(Vec::as_slice)
            .unwrap_or_default();
        for raw in &events[events.len().saturating_sub(MAX_TOOL_EVENTS)..] {
            let mut event: ToolEvent =
                serde_json::from_value(raw.clone()).map_err(|e| e.to_string())?;
            event.full_output = event
                .full_output
                .chars()
                .take(MAX_TOOL_OUTPUT_CHARS)
                .collect();
            event.output = event.output.chars().take(2000).collect();
            b.tool_events.push(event);
        }
        b.tool_calls = data
            .get("tool_calls")
            .and_then(int_value)
            .unwrap_or(events.len() as i64);
        b.iteration = number("iteration");
        b.status = data
            .get("status")
            .map(value_text)
            .unwrap_or_else(|| "error".into());
        b.error = data.get("error").filter(|s| !s.is_null()).map(value_text);
        b.files_changed = number("files_changed");
        b.input_tokens = number("input_tokens");
        b.output_tokens = number("output_tokens");
        b.total_tokens = number("total_tokens");
        b.cache_read_tokens = number("cache_read_tokens");
        b.activity_start_time = Some(0.);
        b.activity_end_time = Some(
            data.get("elapsed")
                .and_then(Value::as_f64)
                .unwrap_or_default(),
        );
        Ok(b)
    }
    pub fn bind_change(&mut self, callback: Option<ChangeCallback>) {
        self._on_change = callback
    }
    pub fn bind_cancel(&self, callback: Option<CancelCallback>) {
        if let Some(control) = &self.control {
            control.bind_cancel(callback)
        }
    }
    pub fn request_cancel(&mut self) -> bool {
        if matches!(self.status.as_str(), "done" | "error")
            || !self.control.as_ref().is_some_and(|c| c.request_cancel())
        {
            return false;
        }
        self.status = "stopping".into();
        self._changed();
        true
    }
    pub fn _changed(&mut self) {
        self.revision += 1;
        if let Some(callback) = &self._on_change {
            callback()
        }
    }
    pub fn _mark_activity(&mut self) {
        let now = monotonic();
        self.activity_start_time.get_or_insert(now);
        self.activity_end_time = Some(now);
    }
    pub fn elapsed(&self) -> f64 {
        let Some(start) = self.activity_start_time else {
            return 0.;
        };
        let end = if matches!(self.status.as_str(), "done" | "error") {
            self.activity_end_time
                .filter(|t| *t != 0.)
                .unwrap_or_else(monotonic)
        } else {
            monotonic()
        };
        end - start
    }
    fn set_status(&mut self, status: &str) {
        self.status = status.into();
        self._changed();
    }
    pub fn on_queued(&mut self) {
        self.set_status("queued")
    }
    pub fn on_start(&mut self) {
        self._mark_activity();
        self.set_status("starting")
    }
    pub fn on_waiting(&mut self) {
        self.set_status("waiting")
    }
    pub fn on_chunk(&mut self, text: &str) {
        self._mark_activity();
        self.streaming_text = _bounded_response(text);
        self.set_status("streaming")
    }
    pub fn on_tool_start(&mut self, tool_name: &str, command: &str, args: Option<JsonMap>) {
        self._mark_activity();
        self.status = "tools".into();
        self.tool_calls += 1;
        self.tool_events.push(ToolEvent {
            tool_name: tool_name.into(),
            command: command.into(),
            iteration: self.iteration,
            arguments: args,
            ..Default::default()
        });
        if self.tool_events.len() > MAX_TOOL_EVENTS {
            self.tool_events
                .drain(..self.tool_events.len() - MAX_TOOL_EVENTS);
        }
        self._changed()
    }
    pub fn on_tool_done(
        &mut self,
        elapsed: f64,
        error: bool,
        output: &str,
        effects: &[ResourceEffect],
    ) {
        self._mark_activity();
        if let Some(event) = self.tool_events.last_mut() {
            event.status = if error { "error" } else { "done" }.into();
            event.elapsed = elapsed;
            event.output = output.chars().take(2000).collect();
            event.full_output = output.chars().take(MAX_TOOL_OUTPUT_CHARS).collect();
            if event.tool_name == "read" && !error {
                for effect in effects {
                    if effect.kind != "read" {
                        continue;
                    }
                    if let (Some(start), Some(end)) = (effect.start, effect.end) {
                        let path = event
                            .arguments
                            .as_ref()
                            .and_then(|args| args.get("path"))
                            .map(value_text)
                            .unwrap_or_else(|| effect.resource.clone());
                        event.command = format!("{path}:{start}-{end}");
                        break;
                    }
                }
            }
        }
        self._changed()
    }
    pub fn on_iteration(&mut self, n: i64) {
        if !self.streaming_text.trim().is_empty() && n != self.iteration {
            self.response_history
                .insert(self.iteration, _bounded_response(&self.streaming_text));
            if self.response_history.len() > MAX_RESPONSE_HISTORY {
                let minimum = *self.response_history.keys().min().unwrap();
                self.response_history.shift_remove(&minimum);
            }
            self.streaming_text.clear();
        }
        self.iteration = n;
        self._changed();
    }
    pub fn on_usage(&mut self, usage_metadata: Option<&JsonMap>) {
        let Some(usage) = usage_metadata.filter(|m| !m.is_empty()) else {
            return;
        };
        let read = |name: &str| usage.get(name).and_then(int_value).filter(|n| *n != 0);
        let input = read("input_tokens")
            .or_else(|| read("prompt_tokens"))
            .unwrap_or_default();
        let output = read("output_tokens")
            .or_else(|| read("completion_tokens"))
            .unwrap_or_default();
        self.input_tokens += input;
        self.output_tokens += output;
        self.total_tokens += read("total_tokens").unwrap_or(input + output);
        self.cache_read_tokens += cache_read_part(Some(usage));
        self._changed();
    }
    pub fn on_done(&mut self, response: &str) {
        self._mark_activity();
        if !response.is_empty() && self.streaming_text.trim().is_empty() {
            self.streaming_text = _bounded_response(response)
        }
        self.set_status("done");
    }
    pub fn on_error(&mut self, error: &str) {
        self._mark_activity();
        self.error = Some(error.into());
        self.set_status("error")
    }
}
