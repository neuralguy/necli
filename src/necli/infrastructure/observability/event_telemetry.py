from __future__ import annotations

from necli.core.models.agent_events import RoundProgressEvent, ToolFinished, ToolStarted
from necli.core.models.events import AgentEvent
from necli.core.models.telemetry import TelemetryEvent
from necli.core.ports.telemetry import TelemetrySink


class TypedEventTelemetry:
    """Emit facts about lifecycle events without exposing prompts or tool output."""

    def __init__(self, *, sink: TelemetrySink) -> None:
        self._sink = sink

    def emit(self, *, event: AgentEvent) -> None:
        """Publish bounded structured metadata from the canonical event stream."""
        if isinstance(event, RoundProgressEvent):
            values = {"phase": event.kind, "index": event.index}
            if event.outcome is not None:
                values["outcome"] = event.outcome
            if event.kind == "usage":
                values["input_tokens"] = event.input_tokens
                values["output_tokens"] = event.output_tokens
            kind = "agent.round.progress"
        elif isinstance(event, ToolStarted):
            values = {"tool": event.call.tool_name}
            kind = "agent.tool.started"
        elif isinstance(event, ToolFinished):
            values = {
                "tool": event.call.tool_name,
                "status": event.result.status,
                "elapsed_seconds": event.elapsed_seconds,
            }
            kind = "agent.tool.finished"
        else:
            return
        self._sink.record(event=TelemetryEvent(kind=kind, values=values))
