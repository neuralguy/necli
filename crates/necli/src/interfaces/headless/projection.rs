use crate::core::models::{
    agent_events::SubagentProgressEvent,
    background::BackgroundJobSnapshot,
    events::AgentEvent,
    primitives::JsonMap,
    tools::{ToolCall, ToolResult},
    usage::{cache_read_part, usage_parts},
};
use serde_json::{json, Value};
use std::collections::HashMap;

pub struct HeadlessProjection {
    collect_details: bool,
    outputs: Vec<String>,
    pending_jobs: HashMap<String, usize>,
    early_completions: HashMap<String, BackgroundJobSnapshot>,
    pub model_calls: usize,
    pub input_tokens: i64,
    pub cache_read_tokens: i64,
    pub output_tokens: i64,
    pub tool_calls: usize,
    pub responses: Vec<JsonMap>,
    pub tools: Vec<JsonMap>,
}

impl Default for HeadlessProjection {
    fn default() -> Self {
        Self::new(true)
    }
}

impl HeadlessProjection {
    pub fn new(collect_details: bool) -> Self {
        Self {
            collect_details,
            outputs: Vec::new(),
            pending_jobs: HashMap::new(),
            early_completions: HashMap::new(),
            model_calls: 0,
            input_tokens: 0,
            cache_read_tokens: 0,
            output_tokens: 0,
            tool_calls: 0,
            responses: Vec::new(),
            tools: Vec::new(),
        }
    }

    fn record_response(
        &mut self,
        text: &str,
        usage: Option<&JsonMap>,
        worker: Option<&SubagentProgressEvent>,
    ) {
        self.model_calls += 1;
        let (input_tokens, output_tokens) = usage_parts(usage);
        // This display adapter can also receive injected events. Never
        // wrap a running total or print negative uncached input; model
        // billing validates its own source data before projection.
        let input_tokens = input_tokens.max(0);
        let output_tokens = output_tokens.max(0);
        let cache_tokens = cache_read_part(usage).clamp(0, input_tokens);
        self.input_tokens = self.input_tokens.saturating_add(input_tokens);
        self.cache_read_tokens = self.cache_read_tokens.saturating_add(cache_tokens);
        self.output_tokens = self.output_tokens.saturating_add(output_tokens);
        if self.collect_details {
            let mut record = JsonMap::from_iter([
                ("text".into(), text.into()),
                ("input_tokens".into(), (input_tokens - cache_tokens).into()),
                ("cache_read_tokens".into(), cache_tokens.into()),
                ("output_tokens".into(), output_tokens.into()),
            ]);
            if let Some(worker) = worker {
                record.insert("worker".into(), worker_identity(worker));
            }
            self.responses.push(record);
        }
    }

    fn record_tool(
        &mut self,
        call: &ToolCall,
        result: &ToolResult,
        worker: Option<&SubagentProgressEvent>,
    ) {
        self.tool_calls += 1;
        if !self.collect_details {
            return;
        }
        let mut record = JsonMap::from_iter([
            ("name".into(), call.tool_name.clone().into()),
            ("args".into(), Value::Object(call.args.clone())),
            ("status".into(), result.status.clone().into()),
            ("exit_code".into(), result.exit_code.into()),
            ("output".into(), result.output.clone().into()),
            ("command".into(), result.command.clone().into()),
        ]);
        if let Some(worker) = worker {
            record.insert("worker".into(), worker_identity(worker));
        }
        if let Some(id) = result
            .data
            .get("background_task_id")
            .and_then(Value::as_str)
        {
            record.insert("task_id".into(), id.into());
            if let Some(job) = self.early_completions.remove(id) {
                apply_completion(&mut record, &job);
            } else {
                record.insert("status".into(), "running".into());
                record.insert("exit_code".into(), Value::Null);
                self.pending_jobs.insert(id.into(), self.tools.len());
            }
        }
        self.tools.push(record);
    }

    pub fn emit(&mut self, event: &AgentEvent) {
        match event {
            AgentEvent::ModelResponseReceived(event) => {
                self.record_response(&event.text, event.usage.as_ref(), None)
            }
            AgentEvent::ToolFinished(event) => self.record_tool(&event.call, &event.result, None),
            AgentEvent::SubagentProgressEvent(event) if event.kind == "usage" => {
                self.record_response(&event.text, event.usage.as_ref(), Some(event));
            }
            AgentEvent::SubagentProgressEvent(event) if event.kind == "tool_finished" => {
                if let (Some(call), Some(result)) = (&event.call, &event.result) {
                    self.record_tool(call, result, Some(event));
                }
            }
            AgentEvent::BackgroundJobEvent(event)
                if self.collect_details && event.kind == "updated" && event.job.deliver_result =>
            {
                let job = &event.job;
                if let Some(index) = self.pending_jobs.remove(&job.id) {
                    apply_completion(&mut self.tools[index], job);
                } else {
                    self.early_completions.insert(job.id.clone(), job.clone());
                }
            }
            _ => {}
        }
    }

    pub fn write(&mut self, text: impl Into<String>) {
        self.outputs.push(text.into());
    }
    pub fn output(&self) -> String {
        self.outputs.concat()
    }
}

fn worker_identity(event: &SubagentProgressEvent) -> Value {
    json!({"run_id":event.run_id,"index":event.index + 1,"model":event.model_label})
}

fn apply_completion(record: &mut JsonMap, job: &BackgroundJobSnapshot) {
    let status = if job.status == "done" { "ok" } else { "error" };
    record.insert("status".into(), status.into());
    record.insert("task_status".into(), job.status.clone().into());
    record.insert("exit_code".into(), job.exit_code.into());
    record.insert("output".into(), job.output.clone().into());
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::models::{agent_events::ToolFinished, events::BackgroundJobEvent};

    #[test]
    fn background_exit_updates_one_call_in_either_event_order() {
        let completed = AgentEvent::from(BackgroundJobEvent {
            kind: "updated".into(),
            job: BackgroundJobSnapshot {
                id: "job".into(),
                deliver_result: true,
                status: "error".into(),
                exit_code: 7,
                output: "failure".into(),
                ..Default::default()
            },
        });
        let started = AgentEvent::from(ToolFinished {
            result: ToolResult {
                data: JsonMap::from_iter([("background_task_id".into(), "job".into())]),
                status: "ok".into(),
                ..Default::default()
            },
            ..Default::default()
        });
        for (first, last) in [(&started, &completed), (&completed, &started)] {
            let mut projection = HeadlessProjection::default();
            projection.emit(first);
            projection.emit(last);
            assert_eq!(projection.tool_calls, 1);
            assert_eq!(projection.tools.len(), 1);
            assert_eq!(projection.tools[0]["exit_code"], 7);
            assert_eq!(projection.tools[0]["status"], "error");
            assert_eq!(projection.tools[0]["output"], "failure");
        }
    }

    #[test]
    fn worker_usage_and_tools_count_once_without_stream_chunks() {
        let mut projection = HeadlessProjection::default();
        let mut event = SubagentProgressEvent {
            kind: "chunk".into(),
            run_id: "delegation".into(),
            index: 1,
            model_label: "small".into(),
            text: "worker result".into(),
            usage: json!({"input_tokens":10,"output_tokens":5,"cache_read_tokens":4})
                .as_object()
                .cloned(),
            ..Default::default()
        };
        projection.emit(&event.clone().into());
        event.kind = "usage".into();
        projection.emit(&event.clone().into());
        event.kind = "tool_finished".into();
        event.call = Some(ToolCall {
            tool_name: "read".into(),
            ..Default::default()
        });
        event.result = Some(ToolResult {
            status: "ok".into(),
            ..Default::default()
        });
        projection.emit(&event.into());
        assert_eq!((projection.model_calls, projection.tool_calls), (1, 1));
        let identity = json!({"run_id":"delegation","index":2,"model":"small"});
        assert_eq!(projection.responses[0]["worker"], identity);
        assert_eq!(projection.responses[0]["text"], "worker result");
        assert_eq!(projection.responses[0]["input_tokens"], 6);
        assert_eq!(projection.responses[0]["cache_read_tokens"], 4);
        assert_eq!(projection.responses[0]["output_tokens"], 5);
        assert_eq!(projection.tools[0]["worker"], identity);
        assert_eq!(projection.tools[0]["name"], "read");
    }
}
