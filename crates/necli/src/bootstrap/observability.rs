use crate::{
    application::agent::telemetry::RunTelemetry,
    infrastructure::observability::{
        loguru_sink::LoguruDiagnosticSink, telemetry::LoguruTelemetrySink,
    },
};
use std::sync::Arc;

pub fn create_telemetry() -> RunTelemetry {
    RunTelemetry::new(Arc::new(LoguruTelemetrySink))
}
pub fn create_diagnostics() -> LoguruDiagnosticSink {
    LoguruDiagnosticSink
}
