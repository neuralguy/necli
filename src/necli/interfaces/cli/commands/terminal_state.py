from __future__ import annotations

from dataclasses import dataclass, field
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from necli.core.ports.interaction import UserInteractionPort
from necli.core.ports.permission import PermissionPolicy

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell
    from necli.interfaces.cli.commands.mentor import Mentor, MentorSession
    from necli.interfaces.cli.ui.agent.mentor_view import MentorView
from necli.interfaces.cli.commands.menus.insights import InsightsTasks
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.dependencies import FrontendServices
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.application.model_routes import ModelRouteResolver
from necli.application.conversation import ApiSession

from rich.console import Console
from rich.markup import escape

from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.commands.helpers import InterruptController
from necli.application.sessions.session import Session
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


@dataclass
class InteractiveState:
    """Store mutable values shared by one interactive loop"""

    session: Session
    interrupt_controller: InterruptController = field(default_factory=InterruptController)
    shell: Shell | None = None
    mascot_hooks: object | None = None
    telegram_bridge: object | None = None
    telegram_frontend: object | None = None
    telegram_events: Callable[[], object] | None = None
    telegram_interactions: Callable[[], tuple[UserInteractionPort, PermissionPolicy]] | None = None
    notifications: object | None = None
    projection: CliAgentProjection = field(default_factory=CliAgentProjection)
    msg_num: int = 0
    cur_model: str = ""
    last_elapsed: float | None = None
    pending_context: list[dict] | None = None
    agent_run: object = None
    lifecycle: object = None
    frontend_runtime: FrontendRuntimeService | None = None
    frontend_services: FrontendServices | None = None
    frontend_sessions: FrontendSessionService | None = None
    frontend_maintenance: FrontendMaintenanceService | None = None
    mentor: Mentor | None = None
    mentor_view: MentorView | None = None
    mentor_session: MentorSession | None = None
    mentor_session_factory: Callable[..., MentorSession] | None = None
    mentor_control_factory: Callable[[], object] | None = None
    mentor_reviewing: bool = False
    mentor_task: str = ""
    mentor_files: str = ""
    mentor_final: str = ""
    mentor_pending_messages: list[str] = field(default_factory=list)

    workdir: str = ""
    prompt_input: object = None
    current_ctx: object = None

    mode_state: dict = field(
        default_factory=lambda: {"mode": "agent"}
    )
    welcome_meta: dict = field(default_factory=dict)
    compressed_at: float = 0.0

    # Per-run optional helper actions are wired by terminal necli.bootstrap.
    api_session: object = None
    model_routes: ModelRouteResolver | None = None
    make_api_session: Callable[..., ApiSession] | None = None
    permissions: object = None
    permission_policy: object = None
    interaction_port: object = None
    poke_answer: Callable[..., Awaitable[tuple[str, str]]] | None = None
    insights_analyze: Callable[..., Awaitable[str]] | None = None
    poke_history: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=5))
    insights_tasks: InsightsTasks = field(default_factory=InsightsTasks)
    insights_generate: object = None
    settings_action: Callable[..., Awaitable[None]] | None = None
    recap_task: object = None
    recap_background_tasks: set[object] = field(default_factory=set)
    background_resume_blocked: bool = False

    def save_session(self) -> None:
        """Persist the current session and report storage errors"""

        try:
            if self.frontend_sessions is None:
                raise RuntimeError("Interactive session persistence is not composed")
            self.frontend_sessions.save(session=self.session)
        except Exception as exc:
            Console().print(
                f"  [{t(role='warning')}]{current_ui_settings().get(key='symbols.warning')}[/{t(role='warning')}] [dim]Save error: {escape(str(exc))}[/dim]"
            )
