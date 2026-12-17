use super::super::configuration::logger::{info, warning};
use crate::core::{models::telemetry::TelemetryEvent, ports::telemetry::TelemetrySink};

/// Record structured telemetry through the configured project logger.
#[derive(Clone, Copy, Debug, Default)]
pub struct LoguruTelemetrySink;
impl TelemetrySink for LoguruTelemetrySink {
    fn record(&self, event: TelemetryEvent) {
        let mut fields = event.context;
        fields.extend(event.values);
        if event.kind == "round.gap.slow" {
            warning(&event.kind, &fields)
        } else {
            info(&event.kind, &fields)
        }
    }
}
