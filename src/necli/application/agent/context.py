import asyncio
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from necli.application.agent.project_stats import StepTracker
from necli.application.agent.subagents.activity import SubagentActivity
from necli.application.conversation import ApiSession
from necli.application.planning.service import PlanService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.archive import ArchiveReference
from necli.core.models.planning import Plan
from necli.core.ports.background import BackgroundManager
from necli.core.ports.cancellation import CancellationSource
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink, NullEventSink
from necli.core.ports.model import ModelConversation
from necli.core.ports.permission import PermissionPolicy
from necli.core.ports.result_cache import ResultCachePort
from necli.core.ports.session_notes import SessionNotesRepository
from necli.core.ports.tokens import TokenCounter
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import FileStateReader

if TYPE_CHECKING:
    from necli.application.agent.telemetry import TurnStats
    from necli.application.skills.service import SkillService


_current_context: ContextVar["AgentContext | None"] = ContextVar("agent_context", default=None)


@dataclass
class AgentContext:
    """Store mutable state used throughout one agent session"""

    history_compressor: Callable[..., Awaitable[str | None]] | None = None
    plan_service: PlanService | None = None
    working_dir: str = field(default_factory=os.getcwd)
    plan_dir: str = ""
    event_handler: EventSink = field(default_factory=NullEventSink)
    permission_policy: PermissionPolicy | None = None
    subagent_max_concurrency: int = 30
    interrupted: bool = False
    hard_interrupted: bool = False
    interrupt_level: int = 0
    mode: str = "agent"
    session_id: str = ""
    step_tracker: StepTracker = field(default_factory=StepTracker)
    silent_console: bool = False
    tool_cancel_scope: CancellationSource | None = None
    api_session: ApiSession | None = None
    conversation: ModelConversation | None = None
    restart_model_request: Callable[[], None] | None = None
    result_cache: ResultCachePort | None = None
    tool_catalog: ToolCatalog | None = None
    tool_executor: ToolExecutor | None = None
    diagnostics: DiagnosticSink | None = None
    token_counter: TokenCounter | None = None
    session_notes: SessionNotesRepository | None = None
    file_state: FileStateReader | None = None
    prompt_assembler: PromptContextAssembler | None = None
    prompt_builder: PromptBuilder | None = None
    subagent_activity: SubagentActivity = field(default_factory=SubagentActivity)
    save_subagent_run: Callable[..., Awaitable[tuple[ArchiveReference, ...]]] | None = None
    background_tasks: set[asyncio.Task] = field(default_factory=set)
    background_manager: BackgroundManager | None = None
    waiting_for_background: bool = False
    routing_state: dict[str, list[dict]] = field(default_factory=dict)
    skills: "SkillService | None" = None
    _turn_stats: "TurnStats | None" = None

    @property
    def plan(self) -> Plan | None:
        """Read the run-owned active plan"""
        if self.plan_service is None:
            return None

        return self.plan_service.plan

    @plan.setter
    def plan(self, value: Plan | None) -> None:
        """Replace the run-owned active plan"""
        if self.plan_service is None:
            raise RuntimeError("Plan service has not been composed")

        self.plan_service.plan = value

    @property
    def effective_plan_dir(self) -> str:
        """Select the directory that persists the active plan"""
        return self.plan_dir or self.working_dir

    def has_running_subagents(self) -> bool:
        """Report unfinished delegated runs owned by this session"""
        return any(
            not task.done() and task.get_name().startswith("subagent-run-")
            for task in self.background_tasks
        )

    def reset_interrupt(self) -> None:
        """Clear interruption state before a new turn"""
        self.interrupted = False
        self.hard_interrupted = False
        self.interrupt_level = 0


def get_current_context() -> "AgentContext | None":
    """Return the context bound for the current execution scope"""
    return _current_context.get()


def set_current_context(*, context: "AgentContext | None") -> object:
    """Bind one agent context for the current execution scope"""
    return _current_context.set(context)


@contextmanager
def use_agent_context(context: "AgentContext") -> Iterator["AgentContext"]:
    """Bind one agent context for the duration of one scope"""
    token = set_current_context(context=context)

    try:
        yield context
    finally:
        _current_context.reset(token)
