from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.core.models.agent_events import RoundProgressEvent, ToolFinished, ToolStarted
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import CompositeEventSink
from necli.infrastructure.observability.event_telemetry import TypedEventTelemetry


class _Sink:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


class _Telemetry:
    def __init__(self):
        self.events = []

    def record(self, event):
        self.events.append(event)


def test_fanout_preserves_event_identity():
    first = TypedEventRecorder()
    frontend = _Sink()
    composite = CompositeEventSink(sinks=(first, frontend))
    event = RoundProgressEvent(kind="start", index=2)

    composite.emit(event=event)

    assert isinstance(first.events, tuple)
    assert len(first.events) == len(frontend.events) == 1
    assert first.events[0] is event
    assert frontend.events[0] is event


def test_telemetry_includes_tool_facts_but_not_tool_content():
    sink = _Telemetry()
    projection = TypedEventTelemetry(sink=sink)
    secret = "provider-key-do-not-log"
    call = ToolCall(id="call-1", tool_name="echo", command="echo", args={"token": secret})
    result = ToolResult(name="echo", status="ok", output=secret)

    projection.emit(event=ToolStarted(call=call))
    projection.emit(event=ToolFinished(call=call, result=result, elapsed_seconds=1.2))
    projection.emit(
        event=RoundProgressEvent(kind="usage", index=3, input_tokens=20, output_tokens=12)
    )

    assert [event.kind for event in sink.events] == [
        "agent.tool.started",
        "agent.tool.finished",
        "agent.round.progress",
    ]
    assert sink.events[0].values == {"tool": "echo"}
    assert sink.events[1].values == {"tool": "echo", "status": "ok", "elapsed_seconds": 1.2}
    assert sink.events[2].values == {
        "phase": "usage",
        "index": 3,
        "input_tokens": 20,
        "output_tokens": 12,
    }
    assert secret not in repr(sink.events)
