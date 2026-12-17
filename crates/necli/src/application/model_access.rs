use crate::core::{
    model_mapper::value_text,
    models::{
        agent::ModelSelection,
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage},
        request::ModelRequest,
        streaming::ModelEvent,
    },
    ports::{events::EventSink, model::ModelGateway, model_access::ModelAccess},
};
use futures::StreamExt;
use serde_json::{json, Value};
use std::{future::Future, pin::Pin, sync::Arc};

pub type SchemaProvider = Arc<dyn Fn(&str) -> Vec<JsonMap> + Send + Sync>;
pub type OnChunk = Arc<dyn Fn(&str) + Send + Sync>;

pub struct ApplicationModelAccess {
    pub schema_provider: SchemaProvider,
    pub gateway: Arc<dyn ModelGateway>,
}
impl ApplicationModelAccess {
    pub fn new(schema_provider: SchemaProvider, gateway: Arc<dyn ModelGateway>) -> Self {
        Self {
            schema_provider,
            gateway,
        }
    }
}
impl ModelAccess for ApplicationModelAccess {
    fn schemas(&self, mode: &str) -> Vec<JsonMap> {
        (self.schema_provider)(mode)
    }
    fn request<'a>(
        &'a self,
        selection: ModelSelection,
        messages: Vec<BaseMessage>,
        tools: Vec<JsonMap>,
        on_chunk: Option<OnChunk>,
        event_sink: Option<Arc<dyn EventSink>>,
        generation_options: Option<JsonMap>,
    ) -> Pin<Box<dyn Future<Output = Result<AIMessage, String>> + Send + 'a>> {
        Box::pin(async move {
            let conversation = self.gateway.open(selection)?;
            let request = ModelRequest {
                native_messages: messages,
                metadata: JsonMap::from_iter([("provider_tools".into(), json!(tools))]),
                stream: on_chunk.is_some(),
                throttle_text: false,
                bill_usage: false,
                report_round_model: false,
                generation_options: generation_options.unwrap_or_default(),
                event_sink,
                ..Default::default()
            };
            let mut completed = None;
            {
                let mut events = conversation.events(request);
                while let Some(event) = events.next().await {
                    match event {
                        ModelEvent::TextDelta(delta) => {
                            if let Some(callback) = &on_chunk {
                                callback(&delta.text);
                                // Hand cancellation back to the stream owner before
                                // acknowledging this chunk and polling the provider again.
                                tokio::task::yield_now().await;
                            }
                        }
                        ModelEvent::Completed(response) => completed = Some(response),
                        ModelEvent::Failed(failure) => return Err(failure.error),
                        _ => (),
                    }
                }
            }
            let metadata = completed
                .ok_or("Model conversation ended without a terminal response")?
                .metadata;
            let mut message = AIMessage::new(metadata.get("text").map(value_text).unwrap_or_default());
            message.tool_calls = metadata
                .get("tool_calls")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(|v| v.as_object().cloned())
                .collect();
            message.additional_kwargs.insert(
                "reasoning_content".into(),
                metadata
                    .get("reasoning_content")
                    .cloned()
                    .unwrap_or_else(|| "".into()),
            );
            message.usage_metadata = metadata
                .get("usage_metadata")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            message.response_metadata.insert(
                "finish_reason".into(),
                metadata
                    .get("finish_reason")
                    .cloned()
                    .unwrap_or_else(|| "".into()),
            );
            Ok(message)
        })
    }
}
