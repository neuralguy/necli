use super::super::configuration::logger::{
    bind, correlation_scope, debug, error, info, log_api_agent, log_api_user, log_span,
    log_tool_call, warning,
};
use crate::core::{
    models::primitives::JsonMap,
    ports::diagnostics::{DiagnosticGuard, DiagnosticSink},
};
use serde_json::Value;

#[derive(Clone, Copy, Debug, Default)]
pub struct LoguruDiagnosticSink;
impl DiagnosticSink for LoguruDiagnosticSink {
    fn record(&self, level: &str, event_name: &str, message: &str, values: &JsonMap) {
        let mut fields = values.clone();
        if !message.is_empty() {
            fields.insert("message".to_owned(), Value::from(message));
        }
        let emitter = match level.to_lowercase().as_str() {
            "debug" => debug,
            "info" => info,
            "warning" => warning,
            "error" => error,
            _ => panic!("Unknown diagnostic level: {level}"),
        };
        emitter(event_name, &fields);
    }
    fn span(&self, event_name: &str, values: &JsonMap) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(log_span(event_name, None, values))
    }
    fn scope(&self) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(correlation_scope())
    }
    fn correlate(&self, values: &JsonMap) {
        bind(values)
    }
    fn transcript(&self, role: &str, payload: &str, values: &JsonMap) {
        self.transcript_with(role, payload, values, log_tool_call)
            .unwrap_or_else(|e| panic!("{e}"))
    }
}
impl LoguruDiagnosticSink {
    pub fn transcript_with(
        &self,
        role: &str,
        payload: &str,
        values: &JsonMap,
        log_tool_call: impl FnOnce(&str, Option<&JsonMap>, &str, Option<i64>),
    ) -> Result<(), String> {
        let id = values.get("request_id").and_then(Value::as_i64);
        match role {
            "user" => log_api_user(payload, id),
            "agent" => log_api_agent(
                payload,
                values["cache_tokens"].as_i64().unwrap_or_default(),
                values["input_tokens"].as_i64().unwrap_or_default(),
                values["tools_num"].as_i64().unwrap_or_default(),
                id,
                values["provider"].as_str().unwrap_or("unknown"),
                values["model"].as_str().unwrap_or("unknown"),
            ),
            "tool" => log_tool_call(
                values.get("tool").and_then(Value::as_str).unwrap_or("tool"),
                values.get("args").and_then(Value::as_object),
                payload,
                id,
            ),
            _ => return Err(format!("Unsupported transcript role: {role}")),
        }

        Ok(())
    }
}
