use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Record a telemetry kind and associated values
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TelemetryEvent {
    pub kind: String,
    pub values: JsonMap,
    pub context: JsonMap,
}
