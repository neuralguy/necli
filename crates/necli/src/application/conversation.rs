use crate::core::{
    models::{
        agent::ModelSelection,
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage, HumanMessage},
        providers::ModelCapabilities,
    },
    ports::model::ModelGateway,
};
use indexmap::IndexMap;
use serde_json::Value;
use std::{path::PathBuf, sync::Arc};

pub type ImageReader = Arc<dyn Fn(&[PathBuf]) -> Result<Vec<Value>, String> + Send + Sync>;

/// Neutral messages and image state of exactly one selected conversation.
#[derive(Clone)]
pub struct ApiSession {
    pub selection: ModelSelection,
    pub gateway: Arc<dyn ModelGateway>,
    pub read_images: Option<ImageReader>,
    pub messages: Vec<BaseMessage>,
    pub request_count: i64,
    pub image_description_cache: IndexMap<String, String>,
}

impl ApiSession {
    pub fn new(
        provider_id: &str,
        model_id: &str,
        gateway: Arc<dyn ModelGateway>,
        read_images: Option<ImageReader>,
    ) -> Self {
        Self {
            selection: ModelSelection {
                provider_id: provider_id.into(),
                model_id: model_id.into(),
                ..Default::default()
            },
            gateway,
            read_images,
            messages: vec![],
            request_count: 0,
            image_description_cache: IndexMap::new(),
        }
    }
    pub fn provider_id(&self) -> &str {
        &self.selection.provider_id
    }
    pub fn model_id(&self) -> &str {
        &self.selection.model_id
    }
    pub fn capabilities(&self) -> Result<ModelCapabilities, String> {
        self.gateway
            .open(self.selection.clone())?
            .try_capabilities()
    }
    pub fn add_user(&mut self, content: impl Into<Value>, synthetic: bool) {
        let mut message = HumanMessage::new(content);
        if synthetic {
            message
                .additional_kwargs
                .insert("synthetic".into(), true.into());
        }
        self.messages.push(message.into());
    }
    pub fn add_assistant(
        &mut self,
        content: impl Into<Value>,
        tool_calls: Option<Vec<JsonMap>>,
        reasoning_content: &str,
    ) {
        let mut message = AIMessage::new(content);
        if let Some(calls) = tool_calls {
            message.tool_calls = calls;
        }
        if !reasoning_content.is_empty() {
            message
                .additional_kwargs
                .insert("reasoning_content".into(), reasoning_content.into());
        }
        self.messages.push(message.into());
    }
}
pub type SharedApiSession = Arc<parking_lot::Mutex<ApiSession>>;
