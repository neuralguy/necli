use crate::application::{
    frontend::{
        contracts::{
            FrontendAgentRun, InvalidateModelCallback, ModeChangedCallback, ModelChangedCallback,
        },
        runtime::FrontendRuntimeService,
        session_service::FrontendSessionService,
    },
    sessions::service::SessionService,
};
use std::sync::Arc;

/// Bind a run to its existing session owner and model-cache invalidation.
pub fn create_frontend_runtime(
    agent_run: Arc<dyn FrontendAgentRun>,
    session_service: SessionService,
    invalidate_model_callback: InvalidateModelCallback,
    on_model_changed: Option<ModelChangedCallback>,
    on_mode_changed: Option<ModeChangedCallback>,
) -> (FrontendRuntimeService, FrontendSessionService) {
    let runtime = FrontendRuntimeService::new(
        agent_run,
        on_model_changed,
        on_mode_changed,
        Some(invalidate_model_callback.clone()),
    );
    let sessions = FrontendSessionService::new(session_service, Some(invalidate_model_callback));
    (runtime, sessions)
}
