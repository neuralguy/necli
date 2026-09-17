"""Stores agent-session state outside process-wide mutable state

Objects:
    _current_context - Holds the context active in the current execution context

Classes:
    AgentContext - Stores mutable state used throughout one agent session
        effective_plan_dir - Selects the directory that persists the active plan
        reset_interrupt - Clears interruption state before a new turn

Functions:
    use_agent_context - Activates a context for the duration of a block
    get_current_context - Returns the context active in the current execution context
    set_current_context - Replaces the context active in the current execution context
"""

import asyncio
import contextvars
import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent.planner import Plan
from agent.project_stats import StepTracker
from ui.agent.render_store import RenderStore

if TYPE_CHECKING:
    from agent.events import AgentEventHandler, EventSink
    from agent.telemetry import TurnStats


_current_context: contextvars.ContextVar["AgentContext | None"] = contextvars.ContextVar(
    "agent_context", default=None
)


@contextmanager
def use_agent_context(context: "AgentContext") -> Generator["AgentContext"]:
    """Activate a context for the duration of a block"""
    token = _current_context.set(context)

    try:
        yield context
    finally:
        _current_context.reset(token)


def get_current_context() -> "AgentContext | None":
    """Return the context active in the current execution context"""
    return _current_context.get()


def set_current_context(context: "AgentContext | None") -> None:
    """Replace the context active in the current execution context"""
    _current_context.set(context)


@dataclass
class AgentContext:
    """Store mutable state used throughout one agent session"""

    plan: Plan | None = None
    working_dir: str = field(default_factory=os.getcwd)
    plan_dir: str = ""
    event_handler: "AgentEventHandler | EventSink | None" = None
    interrupted: bool = False
    hard_interrupted: bool = False
    interrupt_level: int = 0
    mode: str = "agent"
    session_id: str = ""
    step_tracker: StepTracker = field(default_factory=StepTracker)
    silent_console: bool = False
    render_store: RenderStore = field(default_factory=RenderStore)
    working_round: object | None = None
    prompt_input: object | None = None
    refresh_status: Callable[[], None] | None = None
    tool_cancel_scope: object | None = None
    memory_query: str = ""
    api_session: object | None = None
    result_cache: object | None = None
    background_tasks: set[asyncio.Task] = field(default_factory=set)
    waiting_for_background: bool = False
    _turn_stats: "TurnStats | None" = None

    @property
    def effective_plan_dir(self) -> str:
        """Select the directory that persists the active plan"""
        return self.plan_dir or self.working_dir

    def reset_interrupt(self) -> None:
        """Clear interruption state before a new turn"""
        self.interrupted = False
        self.hard_interrupted = False
        self.interrupt_level = 0
