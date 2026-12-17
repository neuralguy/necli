use super::primitives::JsonValue;
use super::tools::ToolCall;
use serde::{Deserialize, Serialize};

/// Carries a message and optional tool invocation data
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelMessage {
    pub role: String,
    pub content: JsonValue,
    pub tool_call_id: String,
    pub name: String,
    pub tool_calls: Vec<ToolCall>,
}
