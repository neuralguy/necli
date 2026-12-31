use super::{
    loop_kernel::{
        request_stream, LoopResponse, LoopResult, LoopStop, ModelEventSink, ModelRequestPort,
    },
    requests::ChunkCallback,
};
use crate::core::{
    models::{
        agent_events::ModelResponseReceived,
        request::ModelRequest,
        streaming::{Completed, ModelEvent},
        tools::ToolDescriptor,
    },
    ports::model::ModelConversation,
};
use futures::future::BoxFuture;
use serde_json::{json, Value};
use std::sync::Arc;

#[derive(Clone, Debug, PartialEq)]
pub enum DeliveryEvent {
    Model(ModelEvent),
    Response(ModelResponseReceived),
}
pub type DeliveryCallback =
    Arc<dyn Fn(DeliveryEvent) -> BoxFuture<'static, LoopResult<Option<bool>>> + Send + Sync>;

/// Reuse immutable canonical request fields across tool follow-ups.
#[derive(Clone)]
pub struct CanonicalModelRequestAdapter {
    pub conversation: Arc<dyn ModelConversation>,
    pub canonical_request: Arc<parking_lot::Mutex<ModelRequest>>,
    pub on_chunk: Option<ChunkCallback>,
    pub on_event: Option<DeliveryCallback>,
}
struct Consumer<'a> {
    adapter: &'a CanonicalModelRequestAdapter,
    completed: Option<Completed>,
}
impl ModelEventSink for Consumer<'_> {
    fn consume<'a>(&'a mut self, event: &'a ModelEvent) -> BoxFuture<'a, LoopResult<Option<bool>>> {
        Box::pin(async move {
            if let ModelEvent::Completed(done) = event {
                self.completed = Some(done.clone());
            }
            if let Some(callback) = &self.adapter.on_event {
                if callback(DeliveryEvent::Model(event.clone())).await? == Some(false) {
                    return Ok(Some(false));
                }
                if let ModelEvent::Completed(done) = event {
                    let usage = json!({"input_tokens":done.usage.input_tokens,"output_tokens":done.usage.output_tokens,"cache_read_tokens":done.usage.cache_read_tokens});
                    let received = ModelResponseReceived {
                        text: crate::core::model_mapper::content_to_text(&done.message.content),
                        usage: usage.as_object().cloned(),
                        ..Default::default()
                    };
                    if callback(DeliveryEvent::Response(received)).await? == Some(false) {
                        return Ok(Some(false));
                    }
                }
            }
            if let (ModelEvent::TextDelta(delta), Some(on_chunk)) = (event, &self.adapter.on_chunk)
            {
                on_chunk(&delta.text);
            }
            Ok(None)
        })
    }
}
impl CanonicalModelRequestAdapter {
    pub fn new(
        conversation: Arc<dyn ModelConversation>,
        canonical_request: ModelRequest,
        on_chunk: Option<ChunkCallback>,
        on_event: Option<DeliveryCallback>,
    ) -> Self {
        Self {
            conversation,
            canonical_request: Arc::new(parking_lot::Mutex::new(canonical_request)),
            on_chunk,
            on_event,
        }
    }
}
impl ModelRequestPort for CanonicalModelRequestAdapter {
    fn request(
        &self,
        schemas: Vec<ToolDescriptor>,
        _iteration: i64,
    ) -> BoxFuture<'_, LoopResult<LoopResponse>> {
        Box::pin(async move {
            let prepared = ModelRequest {
                tools: schemas,
                stream: self.on_chunk.is_some(),
                // Headless consumers present type(exc).__name__ and str(exc).
                report_error_type: true,
                ..self.canonical_request.lock().clone()
            };
            let mut consumer = Consumer {
                adapter: self,
                completed: None,
            };
            let outcome =
                request_stream(self.conversation.as_ref(), prepared, Some(&mut consumer)).await?;
            if let Some(mut response) = outcome.response {
                let completed = consumer.completed.ok_or("incomplete")?;
                response
                    .response_metadata
                    .insert("finish_reason".into(), completed.stop_reason.into());
                let mut usage = completed
                    .metadata
                    .get("usage")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default();
                usage.extend(response.usage_metadata.clone());
                response
                    .response_metadata
                    .insert("usage".into(), Value::Object(usage));
                return Ok(response.into());
            }
            if let Some(stop) = outcome.stop {
                if stop.reason == "failed" {
                    if let Some(error) = stop.error {
                        return Err(error.into());
                    }
                }
                return Ok(LoopStop::new(stop.reason).into());
            }
            Ok(LoopStop::new("incomplete").into())
        })
    }
}

impl super::main_policies::MainModelAdapter for CanonicalModelRequestAdapter {
    fn canonical_request(&self) -> ModelRequest {
        self.canonical_request.lock().clone()
    }
    fn set_canonical_request(&self, next: ModelRequest) {
        *self.canonical_request.lock() = next;
    }
}
