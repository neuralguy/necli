use crate::core::{
    models::{agent::UserRequest, background::BackgroundTaskNotification},
    ports::{events::EventSink, interaction::FileDeliveryPort},
};
use std::sync::Arc;

pub type ChunkCallback = Arc<dyn Fn(&str) + Send + Sync>;
#[derive(Clone)]
pub struct AgentRunRequest {
    pub request: UserRequest,
    pub on_chunk: Option<ChunkCallback>,
    pub response_format_hint: Option<&'static str>,
    pub history: Option<String>,
    pub is_continuation: bool,
    pub background_resume: bool,
    pub user_initiated: bool,
    pub background_notifications: Option<Vec<BackgroundTaskNotification>>,
    pub runtime_events: Vec<String>,
    pub event_sink: Option<Arc<dyn EventSink>>,
    pub file_delivery: Option<Arc<dyn FileDeliveryPort>>,
}
impl Default for AgentRunRequest {
    fn default() -> Self {
        Self {
            request: UserRequest::default(),
            on_chunk: None,
            response_format_hint: None,
            history: None,
            is_continuation: false,
            background_resume: false,
            user_initiated: true,
            background_notifications: None,
            runtime_events: vec![],
            event_sink: None,
            file_delivery: None,
        }
    }
}
