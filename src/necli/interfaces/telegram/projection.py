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
)
from necli.core.models.archive import ArchiveReference
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.cancellation import SubagentControlPort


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
    control: object
    status: str = "queued"
    elapsed: float = 0.0
    total_tokens: int = 0
    error: str = ""
    streaming_text: str = ""
    response_history: dict[int, str] = field(default_factory=dict)
    tool_events: list = field(default_factory=list)
    revision: int = 0
    phase: str = ""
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

    def remember_response(self, *, iteration: int, text: str) -> None:
        """Retain recent responses without discarding the complete final answer"""
        self.response_history[iteration] = text

        while len(self.response_history) > 32:
            del self.response_history[min(self.response_history)]


@dataclass
class TelegramSubagentToolEvent:
    """Store one Telegram-visible tool activity"""

    status: str
    emoji: str
    command: str


@dataclass
class TelegramSubagentRun:
    """Group buffers displayed by a Telegram run card"""

    name: str
    buffers: list[TelegramSubagentBuffer]
    phased: bool
    running: bool = True
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    run_control: SubagentControlPort | None = None

    def phase_names(self) -> list[str]:
        """Return available phases in submission order"""
        return list(dict.fromkeys(buffer.phase for buffer in self.buffers))

    def phase_buffers(self, phase: str) -> list[TelegramSubagentBuffer]:
        """Return tasks belonging to one phase"""
        return [buffer for buffer in self.buffers if buffer.phase == phase]

    def _total_elapsed(self) -> float:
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

    def __init__(self, *, current_session: Callable[[], Session | None] | None = None) -> None:
        """Initialize empty round and subagent state"""
        self._current_session = current_session
        self._round_session_id: str | None = None
        self._working: TelegramWorkingRound | None = None
        self.subagent_runs = {}
        self.active_subagent_run = None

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

    def reset_round(self) -> None:
        """Discard metrics when a new chat is requested"""
        self._working = None

    def emit(self, event) -> None:
        """Apply one factual round or subagent event"""
        if isinstance(event, RoundProgressEvent):
            working = self.working

            if event.kind == "start" or (event.kind == "continue" and working is None):
                working = TelegramWorkingRound()

                if self._current_session is not None:
                    session = self._current_session()

                    if session is not None:
                        working.started_cost = session.total_cost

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
                        working.ended_cost = session.total_cost
            elif event.kind == "subagent_usage":
                working.input_tokens += event.input_tokens
                working.output_tokens += event.output_tokens
                working.cache_read_tokens += event.cache_read_tokens

            return

        if isinstance(event, SubagentRunStarted):
            buffers = [TelegramSubagentBuffer(index=index, label=task.label or f"Sub{index + 1}", prompt=task.prompt, control=event.controls[index], phase=task.phase or "") for index, task in enumerate(event.tasks)]
            run = TelegramSubagentRun(name=event.name, buffers=buffers, phased=event.phased, run_control=event.run_control)
            self.subagent_runs[event.run_id] = run
            self.active_subagent_run = run
            return

        if isinstance(event, SubagentWorkerRegistered):
            run = self.subagent_runs.get(event.run_id)
            if run is not None and event.index == len(run.buffers):
                run.buffers.append(TelegramSubagentBuffer(
                    index=event.index, label=event.label, prompt=event.prompt,
                    control=event.control, phase=event.phase,
                ))
            return

        if isinstance(event, SubagentProgressEvent):
            buffer = self.subagent_runs[event.run_id].buffers[event.index]
            buffer.revision += 1
            buffer.elapsed = max(buffer.elapsed, event.elapsed)

            if event.kind == "usage" and event.iteration not in buffer.accounted_usage:
                buffer.accounted_usage.add(event.iteration)
                input_tokens, output_tokens = usage_parts(usage=event.usage)
                buffer.total_tokens += input_tokens + output_tokens
            elif event.kind == "queued":
                buffer.status = "queued"
            elif event.kind in {"started", "resumed"}:
                buffer.status = "starting"
            elif event.kind == "waiting":
                buffer.status = "waiting"
            elif event.kind == "iteration":
                if buffer.streaming_text.strip():
                    buffer.remember_response(iteration=buffer.iteration, text=buffer.streaming_text[-12000:])

                buffer.iteration = event.iteration
                buffer.streaming_text = ""
            elif event.kind == "chunk":
                buffer.status = "streaming"
                buffer.streaming_text = event.text
            elif event.kind == "done":
                buffer.status = "done"
                buffer.streaming_text = event.text
                buffer.remember_response(iteration=event.iteration, text=event.text)
            elif event.kind == "error":
                buffer.status = "error"
                buffer.error = event.text
            elif event.kind == "tool_started":
                buffer.status = "tools"
                buffer.tool_events.append(TelegramSubagentToolEvent(status="running", emoji="", command=event.call.command))
                buffer.tool_events = buffer.tool_events[-120:]
            elif event.kind == "tool_finished":
                tool = buffer.tool_events[-1]

                if event.result.status == "ok":
                    tool.status = "done"
                else:
                    tool.status = "error"

            return

        if isinstance(event, SubagentRunFinished):
            run = self.subagent_runs[event.run_id]

            for result in event.results:
                buffer = run.buffers[result.task_index]

                if result.error:
                    buffer.status = "error"
                    buffer.error = result.error
                else:
                    buffer.status = "done"
                    buffer.streaming_text = result.response

                buffer.elapsed = result.elapsed
                buffer.remember_response(iteration=result.iterations, text=result.response)
                buffer.revision += 1

            run.running = False
            run.ended_at = time.monotonic()

            for buffer in run.buffers:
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
                buffer.revision += 1
