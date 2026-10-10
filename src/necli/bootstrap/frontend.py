from collections.abc import Callable

from necli.application.frontend.dependencies import (
    FrontendAgentRun,
    ModeChangedCallback,
    ModelChangedCallback,
)
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.service import SessionService


def create_frontend_runtime(
    *,
    agent_run: FrontendAgentRun,
    session_service: SessionService,
    invalidate_model_callback: Callable[[], None],
    on_model_changed: ModelChangedCallback | None = None,
    on_mode_changed: ModeChangedCallback | None = None,
) -> tuple[FrontendRuntimeService, FrontendSessionService]:
    """Bind a run to its existing session owner and model-cache invalidation."""
    runtime = FrontendRuntimeService(
        agent_run=agent_run,
        on_model_changed=on_model_changed,
        on_mode_changed=on_mode_changed,
        invalidate_model_callback=invalidate_model_callback,
    )
    sessions = FrontendSessionService(
        session_service=session_service,
        invalidate_model_callback=invalidate_model_callback,
    )
    return runtime, sessions
