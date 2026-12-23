use super::super::tools::tool_calls::native_tool_calls_to_calls;
use crate::core::{
    models::{
        primitives::JsonMap,
        provider_messages::AIMessage,
        request::ModelRequest,
        streaming::ModelEvent,
        tools::{ToolCall, ToolDescriptor, ToolResult},
    },
    ports::{model::ModelConversation, tools::ToolCatalog},
};
use futures::{future::BoxFuture, StreamExt};
use serde_json::json;
use std::{fmt, sync::Arc};

pub fn has_work_calls(calls: &[ToolCall], catalog: &dyn ToolCatalog) -> bool {
    calls.iter().any(|call| {
        catalog
            .get(&call.tool_name)
            .is_none_or(|d| d.category != "control")
    })
}
pub fn finish_text(results: &[ToolResult]) -> Option<String> {
    results
        .iter()
        .find(|r| r.name == "finish" && r.status == "ok")
        .map(|r| r.output.clone())
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LoopStop {
    pub reason: String,
}
impl LoopStop {
    pub fn new(reason: impl Into<String>) -> Self {
        Self {
            reason: reason.into(),
        }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LoopError {
    StreamEarlyAbort,
    Cancelled,
    Failed(String),
}
impl fmt::Display for LoopError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Cancelled => "CancelledError",
            Self::StreamEarlyAbort => "StreamEarlyAbort",
            Self::Failed(e) => e,
        })
    }
}
impl std::error::Error for LoopError {}
impl From<String> for LoopError {
    fn from(s: String) -> Self {
        Self::Failed(s)
    }
}
impl From<&str> for LoopError {
    fn from(s: &str) -> Self {
        Self::Failed(s.into())
    }
}
impl From<crate::core::models::agent_exceptions::TurnStateError> for LoopError {
    fn from(e: crate::core::models::agent_exceptions::TurnStateError) -> Self {
        Self::Failed(e.0)
    }
}
pub type LoopResult<T> = Result<T, LoopError>;
#[derive(Clone, Debug, PartialEq)]
pub enum LoopResponse {
    Assistant(AIMessage),
    Stop(LoopStop),
}
impl From<AIMessage> for LoopResponse {
    fn from(r: AIMessage) -> Self {
        Self::Assistant(r)
    }
}
impl From<LoopStop> for LoopResponse {
    fn from(s: LoopStop) -> Self {
        Self::Stop(s)
    }
}
pub trait ModelRequestPort: Send + Sync {
    fn request(
        &self,
        schemas: Vec<ToolDescriptor>,
        iteration: i64,
    ) -> BoxFuture<'_, LoopResult<LoopResponse>>;
}
pub trait ModelEventSink: Send {
    fn consume<'a>(&'a mut self, event: &'a ModelEvent) -> BoxFuture<'a, LoopResult<Option<bool>>>;
}
impl<F> ModelEventSink for F
where
    F: FnMut(&ModelEvent) -> LoopResult<Option<bool>> + Send,
{
    fn consume<'a>(&'a mut self, event: &'a ModelEvent) -> BoxFuture<'a, LoopResult<Option<bool>>> {
        Box::pin(async move { self(event) })
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StreamStop {
    pub reason: String,
    pub error: Option<String>,
}
#[derive(Clone, Debug, PartialEq)]
pub struct StreamRequestOutcome {
    pub response: Option<AIMessage>,
    pub stop: Option<StreamStop>,
}
impl StreamRequestOutcome {
    pub fn stopped(reason: &str, error: Option<String>) -> Self {
        Self {
            response: None,
            stop: Some(StreamStop {
                reason: reason.into(),
                error,
            }),
        }
    }
}

pub trait ToolExecutionPort: Send + Sync {
    fn execute<'a>(&'a self, calls: &'a [ToolCall]) -> BoxFuture<'a, LoopResult<Vec<ToolResult>>>;
}
pub trait ConversationPort: Send + Sync {
    fn append_assistant(&self, response: &AIMessage) -> LoopResult<()>;
    fn append_tool_results(
        &self,
        native_calls: &[JsonMap],
        results: &mut [ToolResult],
        calls: &[ToolCall],
    ) -> LoopResult<()>;
    fn append_assistant_only(&self, response: &AIMessage) -> LoopResult<()>;
}
pub trait LoopPolicy: Send + Sync {
    fn before_request(&self, iteration: i64) -> LoopResult<Option<LoopStop>>;
    fn should_continue(&self, response: &AIMessage, calls: &mut Vec<ToolCall>) -> LoopResult<bool>;
    fn after_tools(
        &self,
        response: &mut AIMessage,
        calls: &[ToolCall],
        results: &[ToolResult],
    ) -> LoopResult<Option<LoopStop>>;
}
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct RunBudget {
    pub max_iterations: Option<i64>,
}
#[derive(Clone)]
pub struct RunProfile {
    pub name: String,
    pub model: Arc<dyn ModelRequestPort>,
    pub executor: Arc<dyn ToolExecutionPort>,
    pub policy: Arc<dyn LoopPolicy>,
    pub conversation: Arc<dyn ConversationPort>,
    pub has_tool_results: Option<Arc<dyn Fn() -> bool + Send + Sync>>,
}
#[derive(Clone)]
pub struct ToolCatalogView {
    pub get_schemas: Arc<dyn Fn() -> Vec<ToolDescriptor> + Send + Sync>,
}
#[derive(Clone, Debug, PartialEq)]
pub struct LoopOutcome {
    pub response: AIMessage,
    pub iterations: i64,
    pub stop_reason: String,
    pub error: Option<String>,
}
impl LoopOutcome {
    pub fn new(response: AIMessage, iterations: i64, stop_reason: impl Into<String>) -> Self {
        Self {
            response,
            iterations,
            stop_reason: stop_reason.into(),
            error: None,
        }
    }
}

/// Closing the iterator by dropping it covers success, callback errors, early
/// consumer stops, and cancellation of the surrounding future.
pub async fn request_stream(
    conversation: &dyn ModelConversation,
    request: ModelRequest,
    mut on_event: Option<&mut dyn ModelEventSink>,
) -> LoopResult<StreamRequestOutcome> {
    let mut completed = None;
    {
        let mut events = conversation.events(request);
        while let Some(event) = events.next().await {
            if let Some(callback) = on_event.as_deref_mut() {
                if callback.consume(&event).await? == Some(false) {
                    return Ok(StreamRequestOutcome::stopped("consumer_stopped", None));
                }
            }
            match event {
                ModelEvent::Failed(failure) => {
                    return Ok(StreamRequestOutcome::stopped("failed", Some(failure.error)))
                }
                ModelEvent::Completed(response) => completed = Some(response),
                _ => {}
            }
        }
    }
    let Some(completed) = completed else {
        return Ok(StreamRequestOutcome::stopped("incomplete", None));
    };
    let mut response = AIMessage::new(completed.message.content);
    response.tool_calls = completed
        .message
        .tool_calls
        .into_iter()
        .map(|call| {
            json!({"id":call.id,"name":call.tool_name,"args":call.args})
                .as_object()
                .unwrap()
                .clone()
        })
        .collect();
    response.usage_metadata = json!(completed.usage).as_object().unwrap().clone();
    response.response_metadata = completed.metadata;
    Ok(StreamRequestOutcome {
        response: Some(response),
        stop: None,
    })
}

#[derive(Clone, Copy, Default)]
pub struct ModelToolLoop;
impl ModelToolLoop {
    pub async fn run(
        &self,
        profile: &RunProfile,
        catalog: &ToolCatalogView,
        budget: RunBudget,
    ) -> LoopResult<LoopOutcome> {
        let mut response = AIMessage::new("");
        let mut iteration = 0;
        while budget.max_iterations.is_none_or(|limit| iteration < limit) {
            iteration += 1;
            if let Some(stop) = profile.policy.before_request(iteration)? {
                return Ok(LoopOutcome::new(response, iteration, stop.reason));
            }
            let request = profile
                .model
                .request((catalog.get_schemas)(), iteration)
                .await?;
            response = match request {
                LoopResponse::Stop(stop) => {
                    return Ok(LoopOutcome::new(response, iteration, stop.reason))
                }
                LoopResponse::Assistant(assistant) => assistant,
            };
            profile.conversation.append_assistant(&response)?;
            let mut calls = native_tool_calls_to_calls(&response.tool_calls)?;
            if !profile.policy.should_continue(&response, &mut calls)? {
                return Ok(LoopOutcome::new(response, iteration, "complete"));
            }
            let has_tool_results = profile
                .has_tool_results
                .as_ref()
                .is_some_and(|callback| callback());
            if !calls.is_empty() || has_tool_results {
                let mut results = profile.executor.execute(&calls).await?;
                profile.conversation.append_tool_results(
                    &response.tool_calls,
                    &mut results,
                    &calls,
                )?;
                if let Some(stop) = profile
                    .policy
                    .after_tools(&mut response, &calls, &results)?
                {
                    return Ok(LoopOutcome::new(response, iteration, stop.reason));
                }
            } else {
                profile.conversation.append_assistant_only(&response)?;
            }
        }
        Ok(LoopOutcome::new(response, iteration, "budget"))
    }
}
