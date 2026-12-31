use super::super::model_request_scope::model_request_scope;
use super::loop_kernel::{LoopError, LoopResult};
use crate::core::models::{
    agent::{TurnResult, TurnState},
    agent_exceptions::TurnStateError,
    primitives::JsonMap,
};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use parking_lot::Mutex;
use std::{future::Future, ops::Deref, sync::Arc};
use TurnState::*;

pub fn allowed_transitions(state: TurnState) -> &'static [TurnState] {
    match state {
        Created => &[Preparing],
        Preparing => &[RequestingModel, Interrupted, Failed],
        RequestingModel => &[
            ProcessingResponse,
            ExecutingTools,
            WaitingBackground,
            Interrupted,
            Failed,
        ],
        ProcessingResponse => &[
            RequestingModel,
            ExecutingTools,
            WaitingBackground,
            Finalizing,
            Interrupted,
            Failed,
        ],
        ExecutingTools => &[
            WaitingBackground,
            RequestingModel,
            ProcessingResponse,
            Finalizing,
            Interrupted,
            Failed,
        ],
        WaitingBackground => &[
            RequestingModel,
            ProcessingResponse,
            Finalizing,
            Interrupted,
            Failed,
        ],
        Finalizing => &[Completed, Interrupted, Failed],
        Completed | Interrupted | Failed => &[],
    }
}
pub type RoutingState = IndexMap<String, Vec<JsonMap>>;
pub type SharedRoutingState = Arc<Mutex<RoutingState>>;
tokio::task_local! {static CURRENT_TURN: ActiveTurn;}
pub async fn use_agent_turn<F: Future>(turn: &ActiveTurn, operation: F) -> F::Output {
    CURRENT_TURN.scope(turn.clone(), operation).await
}
pub fn current_agent_turn() -> Option<ActiveTurn> {
    CURRENT_TURN.try_with(Clone::clone).ok()
}

/// Shared handle passed across callbacks while one turn is active.
#[derive(Clone)]
pub struct ActiveTurn {
    pub started_at: chrono::DateTime<chrono::Utc>,
    history: Arc<Mutex<Vec<TurnState>>>,
    pub routing_state: SharedRoutingState,
}
impl ActiveTurn {
    pub fn state(&self) -> TurnState {
        *self.history.lock().last().unwrap()
    }
    pub fn history(&self) -> Vec<TurnState> {
        self.history.lock().clone()
    }
    pub fn transition_to(&self, next_state: TurnState) -> Result<(), TurnStateError> {
        let mut history = self.history.lock();
        let state = *history.last().unwrap();
        if !allowed_transitions(state).contains(&next_state) {
            return Err(TurnStateError(format!(
                "invalid turn transition: {} -> {}",
                state.name(),
                next_state.name()
            )));
        }
        history.push(next_state);
        Ok(())
    }
    fn mark(&self, state: TurnState) -> Result<(), TurnStateError> {
        if self.state() == state {
            Ok(())
        } else {
            self.transition_to(state)
        }
    }
    pub fn request_model(&self) -> Result<(), TurnStateError> {
        self.mark(RequestingModel)
    }
    pub fn process_response(&self) -> Result<(), TurnStateError> {
        self.mark(ProcessingResponse)
    }
    pub fn execute_tools(&self) -> Result<(), TurnStateError> {
        self.mark(ExecutingTools)
    }
    pub fn wait_background(&self) -> Result<(), TurnStateError> {
        self.mark(WaitingBackground)
    }
    pub fn _terminate(&self, state: TurnState) -> Result<(), TurnStateError> {
        if matches!(self.state(), Completed | Interrupted | Failed) {
            return Ok(());
        }
        if state == Completed {
            if self.state() == RequestingModel {
                self.process_response()?;
            }
            self.transition_to(Finalizing)?;
        }
        self.transition_to(state)
    }
}
struct TerminateOnDrop(Option<ActiveTurn>);
impl Drop for TerminateOnDrop {
    fn drop(&mut self) {
        if let Some(turn) = &self.0 {
            let state = if std::thread::panicking() {
                Failed
            } else {
                Interrupted
            };
            if allowed_transitions(turn.state()).contains(&state) {
                let _ = turn._terminate(state);
            }
        }
    }
}
type Operation<'a> = Box<dyn FnOnce() -> BoxFuture<'a, LoopResult<TurnResult>> + Send + 'a>;

// Text-only callers predate TurnResult. Keep their marker at this boundary;
// engine replies already carry the real status and may contain arbitrary text.
pub(super) fn text_result(text: String) -> TurnResult {
    TurnResult {
        interrupted: text == "[Interrupted]",
        text,
        ..Default::default()
    }
}

/// Owns the lifecycle and terminal state of exactly one user turn.
pub struct AgentTurn<'a> {
    turn: ActiveTurn,
    operation: Mutex<Option<Operation<'a>>>,
    is_interrupted: Box<dyn Fn() -> bool + Send + Sync + 'a>,
}
impl Deref for AgentTurn<'_> {
    type Target = ActiveTurn;
    fn deref(&self) -> &ActiveTurn {
        &self.turn
    }
}
impl<'a> AgentTurn<'a> {
    pub fn new<F, Fut>(
        operation: F,
        is_interrupted: impl Fn() -> bool + Send + Sync + 'a,
        routing_state: Option<SharedRoutingState>,
    ) -> Self
    where
        F: FnOnce() -> Fut + Send + 'a,
        Fut: Future<Output = Result<String, String>> + Send + 'a,
    {
        Self::new_loop(
            move || async move { operation().await.map_err(LoopError::from) },
            is_interrupted,
            routing_state,
        )
    }
    pub fn new_loop<F, Fut>(
        operation: F,
        is_interrupted: impl Fn() -> bool + Send + Sync + 'a,
        routing_state: Option<SharedRoutingState>,
    ) -> Self
    where
        F: FnOnce() -> Fut + Send + 'a,
        Fut: Future<Output = LoopResult<String>> + Send + 'a,
    {
        Self::new_result(
            move || async move { operation().await.map(text_result) },
            is_interrupted,
            routing_state,
        )
    }
    pub(super) fn new_result<F, Fut>(
        operation: F,
        is_interrupted: impl Fn() -> bool + Send + Sync + 'a,
        routing_state: Option<SharedRoutingState>,
    ) -> Self
    where
        F: FnOnce() -> Fut + Send + 'a,
        Fut: Future<Output = LoopResult<TurnResult>> + Send + 'a,
    {
        Self {
            turn: ActiveTurn {
                started_at: chrono::Utc::now(),
                history: Arc::new(Mutex::new(vec![Created])),
                routing_state: routing_state.unwrap_or_default(),
            },
            operation: Mutex::new(Some(Box::new(move || Box::pin(operation())))),
            is_interrupted: Box::new(is_interrupted),
        }
    }
    pub async fn run(&self) -> Result<TurnResult, String> {
        self.run_loop().await.map_err(|e| e.to_string())
    }
    pub async fn run_loop(&self) -> LoopResult<TurnResult> {
        self.transition_to(Preparing).map_err(|e| e.0)?;
        self.transition_to(RequestingModel).map_err(|e| e.0)?;
        let mut guard = TerminateOnDrop(Some(self.turn.clone()));
        let operation = self
            .operation
            .lock()
            .take()
            .ok_or("turn operation already consumed")?;
        let result = async {
            let mut outcome =
                model_request_scope(0, async move { Ok(operation().await) }).await??;
            if outcome.interrupted || outcome.state == Interrupted || (self.is_interrupted)() {
                self._terminate(Interrupted).map_err(|e| e.0)?
            } else if outcome.state == Failed {
                self._terminate(Failed).map_err(|e| e.0)?
            } else if outcome.state == WaitingBackground {
                self.wait_background().map_err(|e| e.0)?
            } else if self.state() != WaitingBackground {
                self._terminate(Completed).map_err(|e| e.0)?
            }
            outcome.state = self.state();
            outcome.interrupted = outcome.state == Interrupted;
            Ok::<_, LoopError>(outcome)
        }
        .await;
        if let Err(error) = &result {
            let end = if matches!(error, LoopError::Cancelled) {
                Interrupted
            } else {
                Failed
            };
            if allowed_transitions(self.state()).contains(&end) {
                self._terminate(end)?;
            }
        }
        guard.0.take();
        result
    }
}
fn mark(f: fn(&ActiveTurn) -> Result<(), TurnStateError>) -> Result<(), TurnStateError> {
    match current_agent_turn() {
        Some(turn) => f(&turn),
        None => Ok(()),
    }
}
pub fn mark_model_request() -> Result<(), TurnStateError> {
    mark(ActiveTurn::request_model)
}
pub fn mark_response_processing() -> Result<(), TurnStateError> {
    mark(ActiveTurn::process_response)
}
pub fn mark_tool_execution() -> Result<(), TurnStateError> {
    mark(ActiveTurn::execute_tools)
}
pub fn mark_background_wait() -> Result<(), TurnStateError> {
    mark(ActiveTurn::wait_background)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn waiting_is_not_final_and_context_is_restored() {
        let turn = AgentTurn::new(
            || async {
                mark_tool_execution().unwrap();
                mark_background_wait().unwrap();
                Ok("pending".into())
            },
            || false,
            None,
        );
        let result = use_agent_turn(&turn, turn.run()).await.unwrap();
        assert_eq!(result.state, WaitingBackground);
        assert!(current_agent_turn().is_none());
    }
}
