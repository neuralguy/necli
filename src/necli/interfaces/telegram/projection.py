from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from necli.application.sessions.session import Session
from necli.core.models.agent_events import (
    RoundProgressEvent,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
    WorkflowPhaseChanged,
)
from necli.core.models.archive import ArchiveReference
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.cancellation import SubagentControlPort
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.event_mirror import task_tool_entry, tool_emoji


@dataclass(frozen=True)
class TelegramSubagentUsage:
    """Capture the accounted subagent tokens and cost at a point in time"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost: float = 0.0

    @classmethod
    def from_session(cls, *, session: Session) -> TelegramSubagentUsage:
        """Read the current subagent accounting from the session"""
        return cls(
            input_tokens=session.subagent_input_tokens,
            output_tokens=session.subagent_output_tokens,
            cache_read_tokens=session.subagent_cache_read_tokens,
            cost=session.subagent_cost,
        )

    def since(self, *, start: TelegramSubagentUsage) -> TelegramSubagentUsage:
        """Return the usage accumulated since an earlier snapshot"""
        return TelegramSubagentUsage(
            input_tokens=self.input_tokens - start.input_tokens,
            output_tokens=self.output_tokens - start.output_tokens,
            cache_read_tokens=self.cache_read_tokens - start.cache_read_tokens,
            cost=max(0.0, self.cost - start.cost),
        )


@dataclass
class TelegramWorkingRound:
    """Record round metrics and activity without terminal rendering"""

    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    started_cost: float = 0.0
    ended_cost: float | None = None
    started_subagent_usage: TelegramSubagentUsage = field(default_factory=TelegramSubagentUsage)
    ended_subagent_usage: TelegramSubagentUsage | None = None
    ai_requests: int = 0
    call_count: int = 0
    waiting: bool = False
    accounted_usage: set[int] = field(default_factory=set)

    @property
    def elapsed(self) -> float:
        """Return live or completed duration in seconds"""
        end = self.ended_at

        if end is None:
            end = time.monotonic()

        return end - self.started_at


@dataclass
class TelegramSubagentBuffer:
    """Store one subagent's Telegram-visible execution facts"""

    index: int
    label: str
    prompt: str
    control: SubagentControlPort | None
    status: str = "queued"
    elapsed: float = 0.0
    started_at: float | None = None
    model_label: str = ""
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    call_count: int = 0
    failed_calls: int = 0
    error: str = ""
    streaming_text: str = ""
    response_history: dict[int, str] = field(default_factory=dict)
    tool_events: list[TelegramSubagentToolEvent] = field(default_factory=list)
    phase: str = ""
    phase_index: int = 0
    iteration: int = 0
    accounted_usage: set[int] = field(default_factory=set)
    archive_reference: ArchiveReference | None = None

    def __getattribute__(self, name: str):
        """Read completed Telegram details without retaining full worker logs"""
        if name in {"prompt", "streaming_text", "response_history", "tool_events", "error"}:
            reference = object.__getattribute__(self, "archive_reference")

            if reference is not None:
                payload = reference.load()

                if name == "tool_events":
                    return [TelegramSubagentToolEvent(**event) for event in payload[name]]

                if name == "response_history":
                    return {int(key): value for key, value in payload[name].items()}

                return payload[name]

        return super().__getattribute__(name)

    @property
    def terminal(self) -> bool:
        """Return whether the worker has reached a final state"""
        return self.status in {"done", "error", "cancelled", "skipped"}

    @property
    def total_tokens(self) -> int:
        """Return all input and output tokens including cached input"""
        return self.input_tokens + self.output_tokens

    @property
    def duration(self) -> float:
        """Return live worker time or its final elapsed time"""
        if self.started_at is not None and not self.terminal:
            return time.monotonic() - self.started_at

        return self.elapsed

    def remember_response(self, *, iteration: int, text: str) -> None:
        """Retain recent responses without discarding the complete final answer"""
        self.response_history[iteration] = text

        while len(self.response_history) > 32:
            del self.response_history[min(self.response_history)]


@dataclass
class TelegramSubagentToolEvent:
    """Store one Telegram-visible tool activity"""

    status: str
    command: str
    entry: str


@dataclass
class TelegramSubagentRun:
    """Group buffers displayed by a Telegram run card"""

    name: str
    buffers: list[TelegramSubagentBuffer]
    phased: bool
    status: str = "running"
    error: str = ""
    phases: dict[int, str] = field(default_factory=dict)
    active_phase: int | None = None
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    run_control: SubagentControlPort | None = None

    @property
    def running(self) -> bool:
        """Return whether the run is still in progress"""
        return self.status == "running"

    @property
    def elapsed(self) -> float:
        """Return the run duration in seconds"""
        end = self.ended_at

        if end is None:
            end = time.monotonic()

        return end - self.started_at

    def cancel_all(self) -> None:
        """Cancel the workflow or the standalone workers"""
        if self.run_control is not None:
            self.run_control.request_cancel()
            return

        for buffer in self.buffers:
            if buffer.control is not None:
                buffer.control.request_cancel()


class TelegramProjection:
    """Apply events to Telegram-owned read models"""

    def __init__(self, *, current_session: Callable[[], Session | None] | None = None, localization: Localization | None = None) -> None:
        """Initialize empty round and subagent state"""
        self._current_session = current_session
        self.localization = localization
        self._round_session_id: str | None = None
        self._routed_provider: tuple[Session, str, str] | None = None
        self._working: TelegramWorkingRound | None = None
        self.subagent_runs: dict[str, TelegramSubagentRun] = {}

    def _session_id(self) -> str | None:
        """Return the identity of the active session when one is bound"""
        if self._current_session is not None:
            session = self._current_session()

            if session is not None:
                return session.id

        return None

    @property
    def working(self) -> TelegramWorkingRound | None:
        """Return round metrics only for the current session"""
        if self._round_session_id == self._session_id():
            return self._working

        return None

    def routed_provider(self, *, session: Session | None, router_id: str) -> str:
        """Return the account that served the selected router in this chat"""
        route = self._routed_provider

        if route is not None and route[0] is session and route[1] == router_id:
            return route[2]

        return ""

    def reset_round(self) -> None:
        """Discard metrics when a new chat is requested"""
        self._working = None

    def emit(self, event) -> None:
        """Apply one factual round or subagent event"""
        if isinstance(event, RoundProgressEvent):
            if event.kind == "model" and event.router_id and event.provider_id and self._current_session is not None:
                session = self._current_session()

                if session is not None:
                    self._routed_provider = (session, event.router_id, event.provider_id)

            working = self.working

            if event.kind == "start" or (event.kind == "continue" and working is None):
                working = TelegramWorkingRound()

                if self._current_session is not None:
                    session = self._current_session()

                    if session is not None:
                        working.started_cost = session.agent_cost
                        working.started_subagent_usage = TelegramSubagentUsage.from_session(session=session)

                self._working = working
                self._round_session_id = self._session_id()

            if working is None:
                return

            if event.kind in ("start", "continue"):
                working.waiting = False
                working.ai_requests += 1
            elif event.kind == "usage" and event.index not in working.accounted_usage:
                working.accounted_usage.add(event.index)
                input_tokens, output_tokens = usage_parts(usage=event.usage)
                working.input_tokens += input_tokens
                working.output_tokens += output_tokens
                working.cache_read_tokens += cache_read_part(usage=event.usage)
            elif event.kind == "calls":
                working.call_count += len(event.names)
            elif event.kind == "waiting":
                working.waiting = True
            elif event.kind == "finish" and working.ended_at is None:
                working.ended_at = time.monotonic()
                working.waiting = False

                if self._current_session is not None:
                    session = self._current_session()

                    if session is not None:
                        working.ended_cost = session.agent_cost
                        working.ended_subagent_usage = TelegramSubagentUsage.from_session(session=session)

            return

        if isinstance(event, SubagentRunStarted):
            buffers = [
                TelegramSubagentBuffer(
                    index=index, label=task.label or task.role, prompt=task.prompt,
                    control=event.controls[index], phase=task.phase or "", phase_index=task.phase_index,
                    model_label=event.model_labels[index],
                )
                for index, task in enumerate(event.tasks)
            ]
            run = TelegramSubagentRun(name=event.name, buffers=buffers, phased=event.phased, run_control=event.run_control)
            self.subagent_runs[event.run_id] = run
            return

        if isinstance(event, WorkflowPhaseChanged):
            run = self.subagent_runs[event.run_id]
            if event.active:
                run.phases[event.index] = event.name
                run.active_phase = event.index
            else:
                run.active_phase = None

            return

        if isinstance(event, SubagentWorkerRegistered):
            run = self.subagent_runs.get(event.run_id)
            if run is not None and event.index == len(run.buffers):
                phase_index = 0

                if event.task is not None:
                    phase_index = event.task.phase_index

                run.buffers.append(TelegramSubagentBuffer(
                    index=event.index, label=event.label or event.role, prompt=event.prompt,
                    control=event.control, phase=event.phase, phase_index=phase_index, model_label=event.model_label,
                ))

            return

        if isinstance(event, SubagentProgressEvent):
            buffer = self.subagent_runs[event.run_id].buffers[event.index]
            if event.model_label:
                buffer.model_label = event.model_label

            if event.kind == "usage" and event.iteration not in buffer.accounted_usage:
                buffer.accounted_usage.add(event.iteration)
                buffer.requests = max(buffer.requests, event.iteration + 1)
                input_tokens, output_tokens = usage_parts(usage=event.usage)
                buffer.input_tokens += input_tokens
                buffer.output_tokens += output_tokens
                buffer.cache_read_tokens += cache_read_part(usage=event.usage)
            elif event.kind == "queued":
                buffer.status = "queued"
            elif event.kind in {"started", "resumed"}:
                buffer.status = "starting"

                if buffer.started_at is None:
                    buffer.started_at = time.monotonic()
            elif event.kind == "waiting":
                buffer.status = "waiting"
            elif event.kind == "iteration":
                if buffer.streaming_text.strip():
                    buffer.remember_response(iteration=buffer.iteration, text=buffer.streaming_text[-12000:])

                buffer.iteration = event.iteration
                buffer.requests = max(buffer.requests, event.iteration + 1)
                buffer.streaming_text = ""
                buffer.status = "starting"
            elif event.kind == "chunk":
                buffer.status = "streaming"
                buffer.streaming_text = event.text
            elif event.kind == "done":
                buffer.status = "done"
                buffer.elapsed = event.elapsed
                buffer.streaming_text = event.text
                buffer.remember_response(iteration=event.iteration, text=event.text)
            elif event.kind == "error":
                buffer.status = "error"
                buffer.elapsed = event.elapsed
                buffer.error = event.text
            elif event.kind == "tool_started":
                buffer.status = "tools"
                buffer.call_count += 1
                call = event.call
                icon = tool_emoji(tool_name=call.tool_name, call=call)
                buffer.tool_events.append(TelegramSubagentToolEvent(
                    status="running", command=call.command, entry=f"{icon} {call.tool_name} …",
                ))
                buffer.tool_events = buffer.tool_events[-120:]
            elif event.kind == "tool_finished":
                tool = buffer.tool_events[-1]
                tool.entry = task_tool_entry(call=event.call, result=event.result, localization=self.localization)

                if event.result.status == "ok":
                    tool.status = "done"
                else:
                    tool.status = "error"
                    buffer.failed_calls += 1

            return

        if isinstance(event, SubagentRunFinished):
            run = self.subagent_runs[event.run_id]

            for result in event.results:
                buffer = run.buffers[result.task_index]

                if result.status in {"skipped", "cancelled"}:
                    buffer.status = result.status
                elif result.error or result.status != "ok":
                    buffer.status = "error"
                else:
                    buffer.status = "done"

                buffer.error = result.error or ""
                buffer.streaming_text = result.response
                buffer.elapsed = result.elapsed
                buffer.requests = max(buffer.requests, result.iterations)
                buffer.remember_response(iteration=result.iterations, text=result.response)

            run.status = event.status

            if run.status == "ok" and not run.phased and any(buffer.status == "error" for buffer in run.buffers):
                run.status = "error"

            run.error = event.error
            run.active_phase = None
            run.ended_at = time.monotonic()
            run.run_control = None

            for buffer in run.buffers:
                if not buffer.terminal:
                    buffer.elapsed = buffer.duration
                    buffer.status = "cancelled"

                buffer.control = None

            if self._current_session is not None:
                session = self._current_session()

                if session is not None:
                    session.pending_subagent_runs.setdefault(event.run_id, {})["telegram"] = [
                        {"prompt": buffer.prompt, "streaming_text": buffer.streaming_text, "response_history": buffer.response_history, "error": buffer.error, "tool_events": [vars(tool) for tool in buffer.tool_events]}
                        for buffer in run.buffers
                    ]

            return

        if isinstance(event, SubagentRunArchiveCompleted) and event.telegram:
            for buffer, reference in zip(self.subagent_runs[event.run_id].buffers, event.telegram, strict=True):
                buffer.prompt = ""
                buffer.streaming_text = ""
                buffer.response_history = {}
                buffer.error = ""
                buffer.tool_events = []
                buffer.archive_reference = reference
