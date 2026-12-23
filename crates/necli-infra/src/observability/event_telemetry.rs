use crate::core::{
    models::{events::AgentEvent, telemetry::TelemetryEvent},
    ports::telemetry::TelemetrySink,
};
use serde_json::json;
use std::sync::Arc;
/// Emit facts about lifecycle events without exposing prompts or tool output.
pub struct TypedEventTelemetry {
    sink: Arc<dyn TelemetrySink>,
}
impl TypedEventTelemetry {
    pub fn new(sink: Arc<dyn TelemetrySink>) -> Self {
        Self { sink }
    }
    pub fn emit(&self, event: &AgentEvent) {
        let (kind, values) = match event {
            AgentEvent::RoundProgressEvent(ev) => {
                let mut values = json!({"phase":ev.kind,"index":ev.index});
                if let Some(outcome) = &ev.outcome {
                    values["outcome"] = json!(outcome)
                }
                if ev.kind == "usage" {
                    values["input_tokens"] = json!(ev.input_tokens);
                    values["output_tokens"] = json!(ev.output_tokens)
                }
                ("agent.round.progress", values)
            }
            AgentEvent::ToolStarted(ev) => {
                ("agent.tool.started", json!({"tool":ev.call.tool_name}))
            }
            AgentEvent::ToolFinished(ev) => (
                "agent.tool.finished",
                json!({"tool":ev.call.tool_name,"status":ev.result.status,"elapsed_seconds":ev.elapsed_seconds}),
            ),
            _ => return,
        };
        self.sink.record(TelemetryEvent {
            kind: kind.to_owned(),
            values: values.as_object().unwrap().clone(),
            ..Default::default()
        });
    }
}
impl crate::core::ports::events::EventSink for TypedEventTelemetry {
    fn emit(&self, event: &AgentEvent) {
        TypedEventTelemetry::emit(self, event)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::models::agent_events::RoundProgressEvent;
    #[derive(Default)]
    struct Capture(parking_lot::Mutex<Vec<TelemetryEvent>>);
    impl TelemetrySink for Capture {
        fn record(&self, event: TelemetryEvent) {
            self.0.lock().push(event);
        }
    }
    #[test]
    fn usage_does_not_expose_conversation() {
        let capture = Arc::new(Capture::default());
        let observer = TypedEventTelemetry::new(capture.clone());
        observer.emit(&AgentEvent::Base);
        observer.emit(
            &RoundProgressEvent {
                kind: "usage".into(),
                index: 3,
                input_tokens: 8,
                output_tokens: 4,
                text: "private".into(),
                ..Default::default()
            }
            .into(),
        );
        let events = capture.0.lock();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].kind, "agent.round.progress");
        assert_eq!(
            json!(events[0].values),
            json!({"phase":"usage","index":3,"input_tokens":8,"output_tokens":4})
        );
    }
}
