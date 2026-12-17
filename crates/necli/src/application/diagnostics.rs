use crate::core::{
    models::primitives::JsonMap,
    ports::diagnostics::{DiagnosticGuard, DiagnosticSink},
};
use serde_json::json;

#[derive(Clone, Copy, Debug, Default)]
pub struct NullDiagnosticSink;
impl DiagnosticSink for NullDiagnosticSink {
    fn record(&self, _: &str, _: &str, _: &str, _: &JsonMap) {}
    fn span(&self, _: &str, _: &JsonMap) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(())
    }
    fn scope(&self) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(())
    }
    fn correlate(&self, _: &JsonMap) {}
    fn transcript(&self, _: &str, _: &str, _: &JsonMap) {}
}
pub fn use_diagnostics(sink: &dyn DiagnosticSink) -> Box<dyn DiagnosticGuard + '_> {
    sink.scope()
}
pub fn emit(
    sink: &dyn DiagnosticSink,
    level: &str,
    event_name: &str,
    message: &str,
    values: Option<&JsonMap>,
) {
    sink.record(
        level,
        event_name,
        message,
        values.unwrap_or(&JsonMap::new()),
    );
}
pub fn span<'a>(
    sink: &'a dyn DiagnosticSink,
    event_name: &str,
    values: Option<&JsonMap>,
) -> Box<dyn DiagnosticGuard + 'a> {
    sink.span(event_name, values.unwrap_or(&JsonMap::new()))
}
pub fn correlate(sink: &dyn DiagnosticSink, values: &JsonMap) {
    sink.correlate(values);
}
pub fn transcript_user(sink: &dyn DiagnosticSink, payload: &str, request_id: Option<i64>) {
    sink.transcript(
        "user",
        payload,
        json!({"request_id":request_id}).as_object().unwrap(),
    );
}
#[allow(clippy::too_many_arguments)]
pub fn transcript_agent(
    sink: &dyn DiagnosticSink,
    payload: &str,
    cache_tokens: i64,
    input_tokens: i64,
    tools_num: i64,
    request_id: i64,
    provider: &str,
    model: &str,
) {
    sink.transcript("agent", payload, json!({
        "cache_tokens":cache_tokens, "input_tokens":input_tokens, "tools_num":tools_num, "request_id":request_id,
        "provider":provider, "model":model
    }).as_object().unwrap());
}
