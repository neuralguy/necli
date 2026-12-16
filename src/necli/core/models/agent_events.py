from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from necli.core.models.archive import ArchiveReference
from necli.core.models.events import AgentEvent
from necli.core.models.planning import Plan
from necli.core.models.primitives import JsonValue
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.cancellation import SubagentControlPort


@dataclass(frozen=True, slots=True)
class ToolStarted(AgentEvent):
    """Describe the start of a tool call"""

    call: ToolCall
    subtitle: str = ""
    elapsed_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class ToolFinished(AgentEvent):
    """Describe the completion of a tool call"""

    call: ToolCall
    result: ToolResult
    subtitle: str = ""
    elapsed_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class ToolCheckpoint(AgentEvent):
    """Describe a durable boundary before dispatch or after an individual result"""

    call: ToolCall
    result: ToolResult | None = None


@dataclass(frozen=True, slots=True)
class ModelResponseReceived(AgentEvent):
    """Describe a completed model response"""

    text: str
    usage: dict | None = None
    reasoning: str = ""
    cancelled: bool = False
    calls: tuple[dict, ...] = ()
    recorded: bool = False
    incomplete: bool = False


@dataclass(frozen=True, slots=True)
class TurnCompleted(AgentEvent):
    """Report the final outcome rather than an individual model response"""

    text: str
    interrupted: bool


@dataclass(frozen=True, slots=True)
class HistoryArchived(AgentEvent):
    """Notify presentation owners after durable compression publication"""


@dataclass(frozen=True, slots=True)
class PlanUpdated(AgentEvent):
    """Describe a change to the active plan"""

    plan: Plan
    action: str = ""
    focus_index: int | None = None


@dataclass(frozen=True, slots=True)
class StatusChanged(AgentEvent):
    """Describe a presentation status update"""

    message: str
    level: str = "info"
    indent: int = 2


@dataclass(frozen=True, slots=True)
class SubagentStarted(AgentEvent):
    """Describe the start of a subagent task"""

    index: int
    total: int
    prompt: str
    model_label: str = ""


@dataclass(frozen=True, slots=True)
class SubagentStatusChanged(AgentEvent):
    """Describe a subagent status update"""

    index: int
    message: str


@dataclass(frozen=True, slots=True)
class SubagentFinished(AgentEvent):
    """Describe the completion of a subagent task"""

    index: int
    result: SubagentResult | None = None


@dataclass(frozen=True, slots=True)
class StreamChunkReceived(AgentEvent):
    """Describe an incremental model stream chunk"""

    text: str
    kind: str = "text"
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class ToolBatchStarted(AgentEvent):
    """Describe the start of an executor tool batch"""

    calls: tuple[ToolCall, ...]


@dataclass(frozen=True, slots=True)
class ToolBatchFinished(AgentEvent):
    """Describe the completion of an executor tool batch"""


@dataclass(frozen=True, slots=True)
class RoundProgressEvent(AgentEvent):
    """Describe a factual change in agent round progress"""

    kind: Literal["start", "continue", "model", "finish", "waiting", "stream", "usage", "calls", "call_started", "call_finished", "retry", "retry_cleared", "subagent_usage", "invalidate"]
    model: str = ""
    index: int = 1
    text: str = ""
    usage: dict | None = None
    call: str = ""
    detail: str = ""
    attempt: int = 0
    total: int = 0
    error: str = ""
    names: tuple[str, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    outcome: str | None = None
    router_id: str = ""
    provider_id: str = ""


@dataclass(frozen=True, slots=True)
class StreamLifecycleEvent(AgentEvent):
    """Describe a stream lifecycle transition"""

    kind: Literal["started", "restarted", "preview_reset", "native_tools", "finished", "completed"]
    model: str = ""
    index: int = 1
    text: str = ""
    reasoning: str = ""
    show_final: bool = True
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class NativeToolProgress(AgentEvent):
    """Describe partial native tool-call progress"""

    index: int
    name: str
    arguments: str
    finished: bool = False


@dataclass(frozen=True, slots=True)
class StatusRefreshRequested(AgentEvent):
    """Request a status refresh"""


@dataclass(frozen=True, slots=True)
class ActivityChanged(AgentEvent):
    """Describe a change in agent activity"""

    activity: str


@dataclass(frozen=True, slots=True)
class ToolCommandReceived(AgentEvent):
    """Describe a received tool command"""

    call: ToolCall
    subtitle: str = ""
    outcome: Literal["received", "skipped_interrupted"] = "received"


@dataclass(frozen=True, slots=True)
class SubagentRunStarted(AgentEvent):
    """Describe the start of a subagent run"""

    run_id: str
    tasks: tuple[SubagentTask, ...]
    model_labels: tuple[str, ...]
    controls: tuple[SubagentControlPort, ...]
    name: str = ""
    phased: bool = False
    run_control: SubagentControlPort | None = None


@dataclass(frozen=True, slots=True)
class WorkflowPhaseChanged(AgentEvent):
    """Describe a named workflow phase opening or closing"""

    run_id: str
    index: int
    name: str
    active: bool


@dataclass(frozen=True, slots=True)
class SubagentWorkerRegistered(AgentEvent):
    """Register an orchestrator-created worker in the active subagent run."""

    run_id: str
    index: int
    label: str
    role: str
    phase: str
    model_label: str
    prompt: str
    control: SubagentControlPort
    task: SubagentTask | None = None


@dataclass(frozen=True, slots=True)
class SubagentProgressEvent(AgentEvent):
    """Describe factual progress within a subagent run"""

    run_id: str
    index: int
    kind: Literal["queued", "started", "waiting", "resumed", "chunk", "iteration", "usage", "tool_started", "tool_finished", "done", "error"]
    text: str = ""
    iteration: int = 0
    usage: dict | None = None
    call: ToolCall | None = None
    result: ToolResult | None = None
    elapsed: float = 0.0
    model_label: str = ""


@dataclass(frozen=True, slots=True)
class SubagentRunFinished(AgentEvent):
    """Describe the completion of a subagent run"""

    run_id: str
    results: tuple[SubagentResult, ...]
    status: Literal["ok", "error", "cancelled"] = "ok"
    error: str = ""


@dataclass(frozen=True, slots=True)
class SubagentRunArchiveCompleted(AgentEvent):
    """Report the outcome of committing completed inspection data"""

    run_id: str
    saved: bool
    telegram: tuple[ArchiveReference, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentNotice(AgentEvent):
    """Describe a presentable application notice"""

    code: str
    parameters: Mapping[str, JsonValue]
    level: str = "info"
    indent: int = 2
