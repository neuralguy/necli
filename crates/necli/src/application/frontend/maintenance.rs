use super::{
    contracts::FrontendAgentRun,
    session_service::{CompressionFactory, FrontendSessionService},
};
use crate::application::sessions::{
    compression::CompressionService, service::SharedSession, session::Session,
};
use futures::future::BoxFuture;
use std::sync::Arc;
pub type RecapGenerator =
    Arc<dyn Fn(String) -> BoxFuture<'static, Result<String, String>> + Send + Sync>;
pub type CompressionGenerator = Arc<
    dyn Fn(String, String) -> BoxFuture<'static, Result<(String, String), String>> + Send + Sync,
>;
#[derive(Clone)]
pub struct FrontendMaintenanceService {
    pub session_service: Arc<FrontendSessionService>,
    pub recap_generator: RecapGenerator,
    pub compression_generator: CompressionGenerator,
    pub compression_prompt: String,
    pub compression_service: CompressionFactory,
}
impl FrontendMaintenanceService {
    pub fn new(
        session_service: Arc<FrontendSessionService>,
        recap_generator: RecapGenerator,
        compression_generator: CompressionGenerator,
        compression_prompt: String,
    ) -> Self {
        Self {
            session_service,
            recap_generator,
            compression_generator,
            compression_prompt,
            compression_service: Arc::new(|s| CompressionService::new(s)),
        }
    }
    pub fn recap_source(&self, session: &mut Session) -> Result<String, String> {
        (self.compression_service)(session).build_compress_text(None)
    }
    pub async fn generate_recap(&self, conversation_text: &str) -> Result<String, String> {
        (self.recap_generator)(conversation_text.to_owned()).await
    }
    pub fn compression_source(
        &self,
        session: &mut Session,
        tail_index: i64,
    ) -> Result<String, String> {
        (self.compression_service)(session).build_compress_text(Some(tail_index))
    }
    pub async fn generate_compression(
        &self,
        history_text: &str,
        action: &str,
    ) -> Result<(String, String), String> {
        (self.compression_generator)(
            format!("{}\n\n{history_text}", self.compression_prompt),
            action.to_owned(),
        )
        .await
    }
    pub fn source_is_current(
        &self,
        session: &mut Session,
        session_id: &str,
        tail_index: i64,
        history_text: &str,
    ) -> Result<bool, String> {
        Ok(session.id == session_id
            && tail_index > 0
            && session.messages.len() >= tail_index as usize
            && self.compression_source(session, tail_index)? == history_text)
    }
    pub async fn commit_compression(
        &self,
        agent_run: Arc<dyn FrontendAgentRun>,
        session: SharedSession,
        compressed_text: &str,
        tail_index: i64,
        model: &str,
    ) -> Result<SharedSession, String> {
        self.session_service
            .compress(
                agent_run,
                session,
                compressed_text,
                model,
                Some(tail_index),
                vec![],
            )
            .await
    }
}
