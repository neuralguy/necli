use super::messages::ModelMessage;
use super::primitives::JsonMap;
use super::primitives::JsonValue;
use super::provider_messages::BaseMessage;
use super::tools::ToolDescriptor;
use crate::ports::events::EventSink;
use crate::ports::result_cache::ResultCachePort;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use std::sync::Arc;
pub type SharedRoutingState = Arc<parking_lot::Mutex<IndexMap<String, Vec<JsonMap>>>>;

/// Identifies an image supplied to a model
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ImageInput {
    pub path: String,
}

/// Carries optional generation controls
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct GenerationParameters {
    pub temperature: Option<f64>,
    pub max_tokens: Option<i64>,
    pub top_p: Option<f64>,
}

/// Carries the normalized model input
#[derive(Clone)]
pub struct ModelRequest {
    pub messages: Vec<ModelMessage>,
    pub system_prompt: String,
    pub tools: Vec<ToolDescriptor>,
    pub images: Vec<ImageInput>,
    pub parameters: GenerationParameters,
    pub metadata: JsonMap,
    pub tool_results: Vec<JsonMap>,
    pub extras: JsonValue,
    pub background_notifications: Vec<JsonValue>,
    pub result_cache: Option<Arc<dyn ResultCachePort>>,
    pub persist_text: Option<String>,
    pub native_messages: Vec<BaseMessage>,
    pub generation_options: JsonMap,
    pub stream: bool,
    pub throttle_text: bool,
    pub bill_usage: bool,
    pub retry_on_error: bool,
    pub report_round_model: bool,
    /// String-only boundaries that need the exception class as well as its
    /// message. Internal presentation flag, not a provider generation option.
    pub report_error_type: bool,
    pub event_sink: Option<Arc<dyn EventSink>>,
    pub routing_state: Option<SharedRoutingState>,
}

impl Default for ModelRequest {
    fn default() -> Self {
        Self {
            messages: Default::default(),
            system_prompt: Default::default(),
            tools: Default::default(),
            images: Default::default(),
            parameters: Default::default(),
            metadata: Default::default(),
            tool_results: Default::default(),
            extras: JsonValue::Object(JsonMap::new()),
            background_notifications: Default::default(),
            result_cache: Default::default(),
            persist_text: Default::default(),
            native_messages: Default::default(),
            generation_options: Default::default(),
            stream: true,
            throttle_text: true,
            bill_usage: true,
            retry_on_error: true,
            report_round_model: true,
            report_error_type: false,
            event_sink: Default::default(),
            routing_state: Default::default(),
        }
    }
}
