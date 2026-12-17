use super::events::EventSink;
use crate::models::{
    agent::ModelSelection,
    primitives::JsonMap,
    provider_messages::{AIMessage, BaseMessage},
};
use std::{future::Future, pin::Pin, sync::Arc};

/// Receives the cumulative text of a model response.
pub type ChunkCallback = Arc<dyn Fn(&str) + Send + Sync>;

/// Supply tool schemas and normalized provider responses
pub trait ModelAccess: Send + Sync {
    /// Return tool schemas for the requested execution mode
    fn schemas(&self, mode: &str) -> Vec<JsonMap>;
    /// Execute a model request with optional cumulative text delivery
    /// Defaults: on_chunk=None, event_sink=None, generation_options=None
    fn request<'a>(
        &'a self,
        selection: ModelSelection,
        messages: Vec<BaseMessage>,
        tools: Vec<JsonMap>,
        on_chunk: Option<ChunkCallback>,
        event_sink: Option<Arc<dyn EventSink>>,
        generation_options: Option<JsonMap>,
    ) -> Pin<Box<dyn Future<Output = Result<AIMessage, String>> + Send + 'a>>;
}
