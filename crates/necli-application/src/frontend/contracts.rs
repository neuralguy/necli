use crate::{
    application::{
        agent::{
            context::SharedContext,
            loop_kernel::LoopResult,
            main_policies::{ContinuationFactory, ModelDelivery},
            requests::AgentRunRequest,
            subagent_api::MAX_SUBAGENT_CONCURRENCY,
        },
        conversation::{ApiSession, SharedApiSession},
        sessions::service::SharedSession,
    },
    core::{
        models::agent::{AgentMode, ModelSelection, TurnResult},
        ports::{
            events::EventSink,
            interaction::UserInteractionPort,
            model::{ModelConversation, ModelGateway},
            permission::PermissionPolicy,
        },
    },
};
use futures::future::BoxFuture;
use std::{path::PathBuf, sync::Arc};
use tokio::sync::Mutex;

pub type WorkingRoundCallback =
    Arc<dyn Fn(&SharedContext, &str, bool) -> LoopResult<()> + Send + Sync>;
pub type ModelChangedCallback = Arc<dyn Fn(&str) + Send + Sync>;
pub type ModeChangedCallback = Arc<dyn Fn(&str) + Send + Sync>;
pub type InvalidateModelCallback = Arc<dyn Fn() + Send + Sync>;
pub trait FrontendRunRuntime: Send + Sync {
    fn model_gateway(&self) -> Arc<dyn ModelGateway>;
}
pub trait FrontendAgentRun: Send + Sync {
    fn context(&self) -> SharedContext;
    fn conversation(&self) -> Arc<dyn ModelConversation>;
    fn model(&self) -> ModelSelection;
    fn set_model(&self, model: ModelSelection);
    fn mode(&self) -> AgentMode;
    fn set_mode(&self, mode: AgentMode);
    fn working_directory(&self) -> PathBuf;
    fn session(&self) -> Option<SharedSession>;
    fn runtime(&self) -> Arc<dyn FrontendRunRuntime>;
    fn turn_lock(&self) -> Arc<Mutex<()>>;
    fn execute(&self, request: AgentRunRequest) -> BoxFuture<'_, LoopResult<TurnResult>>;
    fn replace_conversation(&self, conversation: Arc<dyn ModelConversation>) -> Result<(), String>;
    fn replace_session(&self, session: SharedSession) -> Result<(), String>;
    fn close(&self) -> BoxFuture<'_, Result<(), String>>;
}
#[derive(Clone)]
pub struct AgentRunOptions {
    pub provider_id: String,
    pub model_id: String,
    pub display_name: String,
    pub working_directory: String,
    pub mode: String,
    pub session: Option<SharedSession>,
    pub api_session: Option<SharedApiSession>,
    pub event_sink: Option<Arc<dyn EventSink>>,
    pub permission_policy: Option<Arc<dyn PermissionPolicy>>,
    pub subagent_max_concurrency: i64,
    pub interaction_port: Option<Arc<dyn UserInteractionPort>>,
    pub delivery: Option<Arc<dyn ModelDelivery>>,
    pub continuation: Option<ContinuationFactory>,
    pub working_round: Option<WorkingRoundCallback>,
    pub background: bool,
}
impl Default for AgentRunOptions {
    fn default() -> Self {
        Self {
            provider_id: String::new(),
            model_id: String::new(),
            display_name: String::new(),
            working_directory: String::new(),
            mode: "agent".into(),
            session: None,
            api_session: None,
            event_sink: None,
            permission_policy: None,
            subagent_max_concurrency: MAX_SUBAGENT_CONCURRENCY,
            interaction_port: None,
            delivery: None,
            continuation: None,
            working_round: None,
            background: false,
        }
    }
}
pub type AgentRunFactory =
    Arc<dyn Fn(AgentRunOptions) -> Result<Arc<dyn FrontendAgentRun>, String> + Send + Sync>;
pub fn api_session(conversation: &dyn ModelConversation) -> Result<SharedApiSession, String> {
    conversation
        .session()
        .downcast::<parking_lot::Mutex<ApiSession>>()
        .map_err(|_| "Conversation has no API session".into())
}
