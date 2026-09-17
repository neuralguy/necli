"""Store mutable state for the interactive command loop

Classes:
    InteractiveState: Stores mutable values shared by one interactive loop
        save_session: Persists the current session and reports storage errors
"""

from dataclasses import dataclass, field

from rich.console import Console
from rich.markup import escape

from commands.goal import Goal
from config.themes import t
from session import storage
from session.session import Session
from ui.agent.goal_view import GoalView


@dataclass
class InteractiveState:
    """Store mutable values shared by one interactive loop"""

    session: Session
    msg_num: int = 0
    cur_model: str = ""
    last_elapsed: float | None = None
    pending_context: list[dict] | None = None
    agent_run: object = None
    goal: Goal | None = None
    goal_view: GoalView | None = None
    goal_evaluating: bool = False

    workdir: str = ""
    prompt_input: object = None
    current_ctx: object = None

    mode_state: dict = field(
        default_factory=lambda: {"mode": "agent", "changed": False}
    )
    history_cleared_at: float = 0.0
    compressed_at: float = 0.0

    recap_task: object = None
    recap_background_tasks: set[object] = field(default_factory=set)
    background_resume_blocked: bool = False
    memory_background_tasks: set[object] = field(default_factory=set)
    memory_cleanup_started: bool = False

    def save_session(self) -> None:
        """Persist the current session and report storage errors"""

        try:
            storage.save(session=self.session)
        except Exception as exc:
            Console().print(
                f"  [{t(role='warning')}]⚠[/{t(role='warning')}] [dim]Save error: {escape(str(exc))}[/dim]"
            )
