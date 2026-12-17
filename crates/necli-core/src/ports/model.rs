use super::diagnostics::DiagnosticGuard;
use crate::models::agent::ModelSelection;
use crate::models::primitives::JsonMap;
use crate::models::providers::ModelCapabilities;
use crate::models::request::ModelRequest;
use crate::models::streaming::ModelEvent;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

/// Defines a streaming model conversation
pub trait ModelConversation: Send + Sync {
    /// Returns the model selected by the conversation
    fn selection(&self) -> ModelSelection;
    /// Returns the immutable capabilities of the selected model
    fn capabilities(&self) -> ModelCapabilities;
    /// Resolving capabilities may instantiate the first route of a composite
    /// model. Report invalid selections before issuing any provider request.
    fn try_capabilities(&self) -> Result<ModelCapabilities, String> {
        Ok(self.capabilities())
    }
    /// Returns the transitional native session used by existing run consumers
    fn session(&self) -> Arc<dyn std::any::Any + Send + Sync>;
    /// Activates the conversation's native request context
    fn activate(&self) -> Box<dyn DiagnosticGuard + '_>;
    /// Resets provider history owned by the conversation
    fn reset(&self);
    /// Closes unmatched native tool calls
    fn close_pending_calls(&self, reason: &str) -> i64;
    /// Record a terminal tool batch without issuing another model request
    fn record_tool_results(&self, results: Vec<JsonMap>);
    /// Returns the asynchronous model event stream
    fn events(
        &self,
        request: ModelRequest,
    ) -> Pin<Box<dyn futures_core::Stream<Item = ModelEvent> + Send + '_>>;
    /// Closes the conversation
    fn close(&self) -> Pin<Box<dyn Future<Output = ()> + Send + '_>>;
    /// Invokes the model by consuming its normalized event stream
    fn invoke(
        &self,
        request: ModelRequest,
    ) -> Pin<Box<dyn Future<Output = ModelEvent> + Send + '_>>;
}

/// Defines model conversation creation
pub trait ModelGateway: Send + Sync {
    /// Opens a conversation for a model selection
    fn open(&self, selection: ModelSelection) -> Result<Arc<dyn ModelConversation>, String>;
    /// Closes model gateway resources
    fn close(&self) -> Pin<Box<dyn Future<Output = ()> + Send + '_>>;
}
