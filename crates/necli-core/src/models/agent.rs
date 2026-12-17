pub use super::mode::AgentMode;
use super::tools::ToolResult;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Names the lifecycle states used by the turn state machine
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
#[repr(i64)]
pub enum TurnState {
    #[default]
    Created = 1,
    Preparing = 2,
    RequestingModel = 3,
    ProcessingResponse = 4,
    ExecutingTools = 5,
    WaitingBackground = 6,
    Finalizing = 7,
    Completed = 8,
    Interrupted = 9,
    Failed = 10,
}

impl TurnState {
    pub const CREATED: Self = Self::Created;
    pub const PREPARING: Self = Self::Preparing;
    pub const REQUESTING_MODEL: Self = Self::RequestingModel;
    pub const PROCESSING_RESPONSE: Self = Self::ProcessingResponse;
    pub const EXECUTING_TOOLS: Self = Self::ExecutingTools;
    pub const WAITING_BACKGROUND: Self = Self::WaitingBackground;
    pub const FINALIZING: Self = Self::Finalizing;
    pub const COMPLETED: Self = Self::Completed;
    pub const INTERRUPTED: Self = Self::Interrupted;
    pub const FAILED: Self = Self::Failed;
    pub const fn value(self) -> i64 {
        self as i64
    }
    pub const fn name(self) -> &'static str {
        match self {
            Self::Created => "CREATED",
            Self::Preparing => "PREPARING",
            Self::RequestingModel => "REQUESTING_MODEL",
            Self::ProcessingResponse => "PROCESSING_RESPONSE",
            Self::ExecutingTools => "EXECUTING_TOOLS",
            Self::WaitingBackground => "WAITING_BACKGROUND",
            Self::Finalizing => "FINALIZING",
            Self::Completed => "COMPLETED",
            Self::Interrupted => "INTERRUPTED",
            Self::Failed => "FAILED",
        }
    }
}

/// Carries user text and image paths into an agent run
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct UserRequest {
    pub text: String,
    pub images: Vec<PathBuf>,
}

/// Identifies the provider model selected for an agent run
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelSelection {
    pub provider_id: String,
    pub model_id: String,
    pub display_name: String,
}

/// Carries normalized token accounting from a provider response
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TokenUsage {
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
}

impl TokenUsage {
    /// Add an entire sample, or reject it without changing any counter.
    pub fn checked_add(&self, other: &Self) -> Option<Self> {
        Some(Self {
            input_tokens: self.input_tokens.checked_add(other.input_tokens)?,
            output_tokens: self.output_tokens.checked_add(other.output_tokens)?,
            cache_read_tokens: self
                .cache_read_tokens
                .checked_add(other.cache_read_tokens)?,
        })
    }
}

/// Carries the completed turn outcome to its caller
#[derive(Clone, Debug, PartialEq, Default)]
pub struct TurnResult {
    pub text: String,
    pub state: TurnState,
    pub usage: TokenUsage,
    pub tool_results: Vec<ToolResult>,
    pub interrupted: bool,
}
