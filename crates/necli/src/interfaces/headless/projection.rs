use crate::core::models::{
    events::AgentEvent,
    primitives::JsonMap,
    usage::{cache_read_part, usage_parts},
};
use serde_json::Value;

pub struct HeadlessProjection {
    collect_details: bool,
    outputs: Vec<String>,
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
            model_calls: 0,
            input_tokens: 0,
            cache_read_tokens: 0,
            output_tokens: 0,
            tool_calls: 0,
            responses: Vec::new(),
            tools: Vec::new(),
        }
    }

    pub fn emit(&mut self, event: &AgentEvent) {
        match event {
            AgentEvent::ModelResponseReceived(event) => {
                self.model_calls += 1;
                let (input_tokens, output_tokens) = usage_parts(event.usage.as_ref());
                // This display adapter can also receive injected events. Never
                // wrap a running total or print negative uncached input; model
                // billing validates its own source data before projection.
                let input_tokens = input_tokens.max(0);
                let output_tokens = output_tokens.max(0);
                let cache_tokens = cache_read_part(event.usage.as_ref()).clamp(0, input_tokens);
                self.input_tokens = self.input_tokens.saturating_add(input_tokens);
                self.cache_read_tokens = self.cache_read_tokens.saturating_add(cache_tokens);
                self.output_tokens = self.output_tokens.saturating_add(output_tokens);
                if self.collect_details {
                    self.responses.push(JsonMap::from_iter([
                        ("text".into(), event.text.clone().into()),
                        ("input_tokens".into(), (input_tokens - cache_tokens).into()),
                        ("cache_read_tokens".into(), cache_tokens.into()),
                        ("output_tokens".into(), output_tokens.into()),
                    ]));
                }
            }
            AgentEvent::ToolFinished(event) => {
                self.tool_calls += 1;
                if self.collect_details {
                    self.tools.push(JsonMap::from_iter([
                        ("name".into(), event.call.tool_name.clone().into()),
                        ("args".into(), Value::Object(event.call.args.clone())),
                        ("status".into(), event.result.status.clone().into()),
                        ("exit_code".into(), event.result.exit_code.into()),
                        ("output".into(), event.result.output.clone().into()),
                        ("command".into(), event.result.command.clone().into()),
                    ]));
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
