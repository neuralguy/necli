use super::rich_format::{rich_answer, Answer};
use crate::core::models::tools::{ToolCall, ToolResult};
use serde_json::{json, Value};
use std::{fmt, future::Future, time::Duration};
use tokio::task::AbortHandle;

/// Telegram error classes distinguish explicit rejection from uncertain delivery.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TelegramError {
    BadRequest(String),
    EntityTooLarge(String),
    NotFound(String),
    RetryAfter {
        retry_after: Duration,
        message: String,
    },
    Unauthorized(String),
    Forbidden(String),
    Conflict(String),
    Server(String),
    Network(String),
    Api(String),
}
impl TelegramError {
    pub fn rich_rejected(&self) -> bool {
        matches!(
            self,
            Self::BadRequest(_) | Self::EntityTooLarge(_) | Self::NotFound(_)
        )
    }
    pub fn description(&self) -> &str {
        match self {
            Self::BadRequest(s)
            | Self::EntityTooLarge(s)
            | Self::NotFound(s)
            | Self::Unauthorized(s)
            | Self::Forbidden(s)
            | Self::Conflict(s)
            | Self::Server(s)
            | Self::Network(s)
            | Self::Api(s)
            | Self::RetryAfter { message: s, .. } => s,
        }
    }
}
impl fmt::Display for TelegramError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.description())
    }
}
impl std::error::Error for TelegramError {}
impl From<TelegramError> for String {
    fn from(value: TelegramError) -> String {
        value.to_string()
    }
}

/// Retry only explicit flood waits, never an ambiguous delivery.
pub async fn with_flood_wait<T, F: Future<Output = Result<T, TelegramError>>>(
    mut operation: impl FnMut() -> F,
) -> Result<T, TelegramError> {
    for _ in 0..2 {
        match operation().await {
            Err(TelegramError::RetryAfter { retry_after, .. }) => {
                tokio::time::sleep(retry_after).await
            }
            result => return result,
        }
    }
    operation().await
}

#[derive(Clone, Debug, Default)]
pub struct Draft {
    pub id: i64,
    pub generation: i64,
    pub status: String,
    pub text: String,
    pub pending: bool,
    pub visible: bool,
    pub stopped: bool,
    pub can_stop: bool,
    pub refresh: Option<AbortHandle>,
    pub last_render: Option<(Value, bool)>,
}
impl Draft {
    pub fn render(&self) -> Value {
        let (pages, _) = rich_answer(&self.text, true);
        pages.into_iter().next().unwrap_or_else(|| {
            json!({"blocks":[{"type":"thinking","text":self.status}],"skip_entity_detection":true})
        })
    }
}
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ToolMessage {
    pub call: ToolCall,
    pub result: ToolResult,
    pub thread_id: Option<i64>,
}
#[derive(Clone, Debug, Default, PartialEq)]
pub struct FinalAnswer {
    pub answer: Answer,
    pub thread_id: Option<i64>,
}
