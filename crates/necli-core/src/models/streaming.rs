use super::agent::TokenUsage;
use super::messages::ModelMessage;
use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Describes a retry scheduled after a failed model attempt
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelRetryScheduled {
    pub attempt: i64,
    pub total: i64,
    pub error: String,
    /// A provider exception type suitable for the compact retry label.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_name: Option<String>,
    pub delay: f64,
}

/// Describes a model attempt about to be retried
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelRetryAttempted {
    pub attempt: i64,
    pub total: i64,
    pub error: String,
}

/// Carries a generated text fragment
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TextDelta {
    pub text: String,
}

/// Carries a reasoning text fragment
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ReasoningDelta {
    pub text: String,
}

/// Carries a partial tool invocation
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolCallDelta {
    pub index: i64,
    pub id: String,
    pub name: String,
    pub args_chunk: String,
    pub reset: bool,
    pub confirmed: bool,
}

/// Carries updated token usage
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct UsageUpdate {
    pub usage: TokenUsage,
}

/// Carries a completed model message
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Completed {
    pub message: ModelMessage,
    pub stop_reason: String,
    pub usage: TokenUsage,
    pub metadata: JsonMap,
}

/// Carries a model conversation failure
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Failed {
    pub error: String,
}

/// All concrete ModelEvent subtypes, tagged for exhaustive dispatch.
#[derive(Clone, Debug, PartialEq)]
pub enum ModelEvent {
    TextDelta(TextDelta),
    ReasoningDelta(ReasoningDelta),
    ToolCallDelta(ToolCallDelta),
    UsageUpdate(UsageUpdate),
    Completed(Completed),
    Failed(Failed),
}

macro_rules! event_conversions { ($($kind:ident),* $(,)?) => {$(
    impl From<$kind> for ModelEvent {fn from(value:$kind)->Self { Self::$kind(value) }}
)*}; }
event_conversions!(
    TextDelta,
    ReasoningDelta,
    ToolCallDelta,
    UsageUpdate,
    Completed,
    Failed,
);
