import time
from dataclasses import dataclass
from typing import Protocol

from necli.core.models.archive import ArchiveReference
from necli.core.models.effects import ResourceEffect
from necli.core.models.usage import cache_read_part


class SubagentControlProtocol(Protocol):
    """Expose the runtime cancellation operations used by a buffer"""

    def bind_cancel(self, callback) -> None:
        """Bind a runtime cancellation callback"""

    def request_cancel(self) -> bool:
        """Request cancellation and report whether it was accepted"""


@dataclass
class ToolEvent:
    """Store one tool activity event for a subagent"""

    tool_name: str
    command: str
    emoji: str = ""
    status: str = "running"
    elapsed: float = 0.0
    iteration: int = 0
    output: str = ""
    full_output: str = ""
    arguments: dict | None = None


MAX_TOOL_EVENTS = 120
MAX_TOOL_OUTPUT_CHARS = 8192
MAX_RESPONSE_HISTORY = 32
MAX_RESPONSE_CHARS = 12000


def _bounded_response(text: str) -> str:
    """Limit a single recorded response while preserving its most recent content."""
    if len(text) <= MAX_RESPONSE_CHARS:
        return text
    return f"[earlier text truncated]\n{text[-MAX_RESPONSE_CHARS:]}"


class SubagentBuffer:
    """Store pure live execution data for one subagent"""

    def __init__(self, index: int, prompt: str, model_label: str = "", preset: str = "", depends_on: list | None = None, phase: str = "", label: str = "", role: str = "", control: SubagentControlProtocol | None = None):
        """Initialize one subagent execution buffer"""
        self.archive_reference = None
        self.index = index
        self.prompt = prompt
        self.model_label = model_label
        self.preset = preset
        self.role = role
        self.depends_on = list(depends_on or [])
        self.phase = phase
        self.label = label
        self.streaming_text = ""
        self.response_history: dict[int, str] = {}
        self.tool_events: list[ToolEvent] = []
        self.tool_calls = 0
        self.iteration = 0
        self.revision = 0
        self._on_change = None
        self._usage_callback = None
        self.control = control
        self.status = "queued"
        self.error: str | None = None
        self.activity_start_time: float | None = None
        self.activity_end_time: float | None = None
        self.files_changed = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.cache_read_tokens = 0

    def __getattribute__(self, name: str):
        """Read completed buffer details without retaining their live copies"""
        if name in {"prompt", "streaming_text", "response_history", "tool_events", "error"}:
            reference = object.__getattribute__(self, "archive_reference")

            if reference is not None:
                payload = reference.load()

                if name == "tool_events":
                    return [ToolEvent(**event) for event in payload[name]]

                if name == "response_history":
                    return {int(key): value for key, value in payload[name].items()}

                return payload[name]

        return super().__getattribute__(name)

    def archive(self, *, reference: ArchiveReference) -> None:
        """Release live payloads only after their immutable archive is committed"""
        self.prompt = ""
        self.streaming_text = ""
        self.response_history = {}
        self.tool_events = []
        self.error = None
        self.control = None
        self.revision += 1
        self.archive_reference = reference

    def to_dict(self) -> dict:
        """Serialize the complete subagent execution state"""
        if self.archive_reference is not None:
            return self.archive_reference.load()

        return {
            "index": self.index,
            "prompt": self.prompt,
            "model_label": self.model_label,
            "preset": self.preset,
            "depends_on": self.depends_on,
            "phase": self.phase,
            "label": self.label,
            "role": self.role,
            "streaming_text": self.streaming_text,
            "response_history": self.response_history,
            "tool_events": [{**event.__dict__, "output": event.full_output or event.output} for event in self.tool_events[-MAX_TOOL_EVENTS:]],
            "tool_calls": self.tool_calls,
            "iteration": self.iteration,
            "status": self.status,
            "error": self.error,
            "elapsed": self.elapsed,
            "files_changed": self.files_changed,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "cache_read_tokens": self.cache_read_tokens,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SubagentBuffer":
        """Restore one archived subagent execution state"""
        buffer = cls(index=int(data["index"]), prompt=str(data["prompt"]), model_label=str(data.get("model_label", "")), preset=str(data.get("preset", "")), depends_on=list(data.get("depends_on", [])), phase=str(data.get("phase", "")), label=str(data.get("label", "")), role=str(data.get("role", "")))
        buffer.streaming_text = str(data.get("streaming_text", ""))
        buffer.response_history = {int(key): _bounded_response(str(value)) for key, value in list(data.get("response_history", {}).items())[-MAX_RESPONSE_HISTORY:]}
        buffer.tool_events = [ToolEvent(**{**event, "full_output": str(event.get("full_output", ""))[:MAX_TOOL_OUTPUT_CHARS], "output": str(event.get("output", ""))[:2000]}) for event in data.get("tool_events", [])[-MAX_TOOL_EVENTS:]]
        buffer.tool_calls = int(data.get("tool_calls", len(data.get("tool_events", []))))
        buffer.iteration = int(data.get("iteration", 0))
        buffer.status = str(data.get("status", "error"))
        buffer.error = data.get("error")
        buffer.files_changed = int(data.get("files_changed", 0))
        buffer.input_tokens = int(data.get("input_tokens", 0))
        buffer.output_tokens = int(data.get("output_tokens", 0))
        buffer.total_tokens = int(data.get("total_tokens", 0))
        buffer.cache_read_tokens = int(data.get("cache_read_tokens", 0))
        buffer.activity_start_time = 0.0
        buffer.activity_end_time = float(data.get("elapsed", 0.0))
        return buffer

    def bind_change(self, callback) -> None:
        """Bind the callback invoked whenever state changes"""
        self._on_change = callback

    def bind_cancel(self, callback) -> None:
        """Bind cancellation to the task executing this subagent"""
        self.control.bind_cancel(callback=callback)

    def bind_usage(self, callback) -> None:
        """Bind token accounting to each model response"""
        self._usage_callback = callback

    def request_cancel(self) -> bool:
        """Cancel this subagent or remove it from the queue before launch"""
        if self.status in ("done", "error"):
            return False

        if self.control is None:
            return False

        if not self.control.request_cancel():
            return False

        self.status = "stopping"
        self._changed()
        return True

    def _changed(self) -> None:
        """Advance the revision and notify the bound change callback"""
        self.revision += 1

        if self._on_change is not None:
            self._on_change()

    def _mark_activity(self) -> None:
        """Record the current monotonic time as live activity"""
        now = time.monotonic()

        if self.activity_start_time is None:
            self.activity_start_time = now

        self.activity_end_time = now

    @property
    def elapsed(self) -> float:
        """Return live elapsed seconds while running and frozen time after finish"""
        if self.activity_start_time is None:
            return 0.0

        if self.status in ("done", "error"):
            end = self.activity_end_time or time.monotonic()
        else:
            end = time.monotonic()

        return end - self.activity_start_time

    def on_queued(self) -> None:
        """Mark the subagent as queued without starting its activity clock"""
        self.status = "queued"
        self._changed()

    def on_start(self) -> None:
        """Mark the subagent as starting and begin its activity clock"""
        self._mark_activity()
        self.status = "starting"
        self._changed()

    def on_waiting(self) -> None:
        """Keep the worker active while its paired worker runs"""
        self.status = "waiting"
        self._changed()

    def on_chunk(self, text: str) -> None:
        """Update the current streamed response text"""
        self._mark_activity()
        self.streaming_text = _bounded_response(text)
        self.status = "streaming"
        self._changed()

    def on_tool_start(self, tool_name: str, command: str, args: dict | None = None) -> None:
        """Record the start of one tool call"""
        self._mark_activity()
        self.status = "tools"
        self.tool_calls += 1
        self.tool_events.append(ToolEvent(tool_name=tool_name, command=command, iteration=self.iteration, arguments=args))

        if len(self.tool_events) > MAX_TOOL_EVENTS:
            del self.tool_events[:-MAX_TOOL_EVENTS]

        self._changed()

    def on_tool_done(self, elapsed: float = 0.0, error: bool = False, output: str = "", effects: tuple[ResourceEffect, ...] = ()) -> None:
        """Record completion of the most recently started tool call"""
        self._mark_activity()

        if self.tool_events:
            event = self.tool_events[-1]
            if error:
                event.status = "error"
            else:
                event.status = "done"
            event.elapsed = elapsed
            event.output = output[:2000]
            event.full_output = output[:MAX_TOOL_OUTPUT_CHARS]

            if event.tool_name == "read" and not error:
                for effect in effects:
                    if effect.kind == "read" and effect.start is not None and effect.end is not None:
                        path = effect.resource

                        if event.arguments is not None:
                            path = event.arguments.get("path", path)

                        event.command = f"{path}:{effect.start}-{effect.end}"
                        break

        self._changed()

    def on_iteration(self, n: int) -> None:
        """Advance to a new model iteration and preserve prior streamed text"""
        if self.streaming_text.strip() and n != self.iteration:
            self.response_history[self.iteration] = _bounded_response(self.streaming_text)
            if len(self.response_history) > MAX_RESPONSE_HISTORY:
                del self.response_history[min(self.response_history)]
            self.streaming_text = ""

        self.iteration = n
        self._changed()

    def on_usage(self, usage_metadata: dict | None) -> None:
        """Update active token usage from one model response"""
        if not usage_metadata:
            return

        input_tokens = int(usage_metadata.get("input_tokens", 0) or usage_metadata.get("prompt_tokens", 0) or 0)
        output_tokens = int(usage_metadata.get("output_tokens", 0) or usage_metadata.get("completion_tokens", 0) or 0)
        total_tokens = int(usage_metadata.get("total_tokens", 0) or 0) or input_tokens + output_tokens
        cache_read_tokens = cache_read_part(usage=usage_metadata)
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.total_tokens += total_tokens
        self.cache_read_tokens += cache_read_tokens

        if self._usage_callback is not None:
            self._usage_callback(self.model_label, input_tokens, output_tokens, cache_read_tokens)

        self._changed()

    def on_done(self, response: str) -> None:
        """Mark the subagent complete and preserve its final response"""
        self._mark_activity()

        if response and not self.streaming_text.strip():
            self.streaming_text = _bounded_response(response)

        self.status = "done"
        self._changed()

    def on_error(self, error: str) -> None:
        """Mark the subagent failed with an error message"""
        self._mark_activity()
        self.status = "error"
        self.error = error
        self._changed()
