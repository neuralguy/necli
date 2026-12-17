use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Record a permission risk level and supporting facts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct RiskAssessment {
    pub level: String,
    pub facts: Vec<String>,
}

/// Describe an operation requiring a permission decision
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PermissionRequest {
    pub risk: RiskAssessment,
    pub operation: String,
    pub resources: Vec<String>,
    pub parameters: JsonMap,
    pub persistence_key: String,
}

/// Record whether an operation is allowed
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PermissionDecision {
    pub allowed: bool,
    pub reason: String,
}
