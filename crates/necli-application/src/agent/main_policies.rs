use super::{
    context::SharedContext,
    loop_kernel::{LoopOutcome, LoopResult, ModelRequestPort, RunProfile},
    requests::AgentRunRequest,
};
use crate::{
    application::sessions::service::SharedSession,
    core::{
        models::{
            agent::TurnResult,
            request::ModelRequest,
            tools::{ToolCall, ToolDescriptor, ToolResult},
        },
        ports::{
            background::BackgroundManager, events::EventSink, hooks::HookPort,
            model::ModelConversation,
        },
    },
};
use futures::future::BoxFuture;
use std::{any::Any, sync::Arc};

/// Acquired adapters retain a canonical request that continuation operations replace.
pub trait MainModelAdapter: ModelRequestPort + Any {
    fn canonical_request(&self) -> ModelRequest;
    fn set_canonical_request(&self, next: ModelRequest);
}
pub trait ModelDelivery: Send + Sync {
    fn create<'a>(
        &'a self,
        canonical_request: ModelRequest,
        request: &'a AgentRunRequest,
        context: SharedContext,
        conversation: Arc<dyn ModelConversation>,
        model: &'a str,
        session: Option<SharedSession>,
    ) -> BoxFuture<'a, LoopResult<Arc<dyn MainModelAdapter>>>;
}
pub type ExecuteBatch = Arc<
    dyn Fn(
            Vec<ToolCall>,
            Arc<dyn EventSink>,
            SharedContext,
        ) -> BoxFuture<'static, LoopResult<Vec<ToolResult>>>
        + Send
        + Sync,
>;
pub trait Continuation: Send + Sync {
    fn profile(self: Arc<Self>) -> RunProfile;
    fn get_schemas(&self) -> Vec<ToolDescriptor>;
    fn finish(&self, request: &AgentRunRequest, outcome: LoopOutcome) -> LoopResult<TurnResult>;
    fn cancel(&self) -> LoopResult<TurnResult>;
}
pub type ContinuationFactory = Arc<
    dyn Fn(
            Arc<dyn MainModelAdapter>,
            SharedContext,
            Arc<dyn ModelConversation>,
            ExecuteBatch,
            Arc<dyn HookPort>,
            Arc<dyn BackgroundManager>,
        ) -> LoopResult<Arc<dyn Continuation>>
        + Send
        + Sync,
>;
