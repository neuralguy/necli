use crate::models::telemetry::TelemetryEvent;

/// Defines telemetry event recording
pub trait TelemetrySink: Send + Sync {
    /// Records one telemetry event
    fn record(&self, event: TelemetryEvent);
}
