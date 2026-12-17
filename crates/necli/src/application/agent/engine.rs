use super::{
    loop_kernel::{
        LoopError, LoopOutcome, LoopResult, ModelToolLoop, RunBudget, RunProfile, ToolCatalogView,
    },
    requests::AgentRunRequest,
};
use crate::core::models::agent::TurnResult;
use futures::future::BoxFuture;
use std::sync::Arc;

#[derive(Clone)]
pub struct PreparedAgentTurn {
    pub profile: RunProfile,
    pub catalog: ToolCatalogView,
    pub budget: RunBudget,
}
pub enum Preparation {
    Prepared(PreparedAgentTurn),
    Finished(TurnResult),
}
pub trait AgentEngineServices: Send + Sync {
    fn prepare<'a>(
        &'a self,
        request: &'a AgentRunRequest,
    ) -> BoxFuture<'a, LoopResult<Preparation>>;
    fn finish(&self, request: &AgentRunRequest, outcome: LoopOutcome) -> LoopResult<TurnResult>;
    fn cancel(&self) -> LoopResult<TurnResult>;
}
pub type AgentEngineServicesFactory =
    Arc<dyn Fn(&AgentRunRequest) -> Arc<dyn AgentEngineServices> + Send + Sync>;
pub enum Services {
    Direct(Arc<dyn AgentEngineServices>),
    Factory(AgentEngineServicesFactory),
}
pub trait Kernel: Send + Sync {
    fn run<'a>(
        &'a self,
        profile: &'a RunProfile,
        catalog: &'a ToolCatalogView,
        budget: RunBudget,
    ) -> BoxFuture<'a, LoopResult<LoopOutcome>>;
}
impl Kernel for ModelToolLoop {
    fn run<'a>(
        &'a self,
        profile: &'a RunProfile,
        catalog: &'a ToolCatalogView,
        budget: RunBudget,
    ) -> BoxFuture<'a, LoopResult<LoopOutcome>> {
        Box::pin(self.run(profile, catalog, budget))
    }
}
struct CancelOnDrop(Option<Arc<dyn AgentEngineServices>>);
impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            if let Some(s) = self.0.take() {
                let _ = s.cancel();
            }
        }
    }
}
pub struct AgentEngine {
    pub r#loop: Arc<dyn Kernel>,
    pub services: Services,
}
impl AgentEngine {
    pub fn new(r#loop: Arc<dyn Kernel>, services: Services) -> Self {
        Self { r#loop, services }
    }
    pub async fn execute(&self, request: &AgentRunRequest) -> LoopResult<TurnResult> {
        let services = match &self.services {
            Services::Direct(s) => s.clone(),
            Services::Factory(f) => f(request),
        };
        let prepared = match services.prepare(request).await? {
            Preparation::Finished(result) => return Ok(result),
            Preparation::Prepared(turn) => turn,
        };
        let mut guard = CancelOnDrop(Some(services.clone()));
        let result = self
            .r#loop
            .run(&prepared.profile, &prepared.catalog, prepared.budget)
            .await;
        guard.0.take();
        match result {
            Err(LoopError::Cancelled) => services.cancel(),
            Err(e) => Err(e),
            Ok(outcome) => services.finish(request, outcome),
        }
    }
}
