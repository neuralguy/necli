import asyncio

import pytest

from necli.application.agent.telemetry import RunTelemetry
from necli.core.models.telemetry import TelemetryEvent


class EventSink:
    """Collects recorded telemetry events for assertions"""

    def __init__(self) -> None:
        """Initialize an empty event collection"""
        self.events = []

    def record(self, *, event: TelemetryEvent) -> None:
        """Store one telemetry event"""
        self.events.append(event)


def test_run_counters_and_session_contexts_are_independent() -> None:
    """Keep turn counters and session contexts local to each telemetry owner"""
    first_sink = EventSink()
    second_sink = EventSink()
    first = RunTelemetry(sink=first_sink)
    second = RunTelemetry(sink=second_sink)
    first_stats = first.start_turn(session_id="one")
    second_stats = second.start_turn(session_id="two")
    next_stats = first.start_turn(session_id="three")
    assert first_stats.context == {"session": "one", "turn": 1, "round": 0}
    assert second_stats.context == {"session": "two", "turn": 1, "round": 0}
    assert next_stats.context == {"session": "three", "turn": 2, "round": 0}
    assert first_stats.context is not second_stats.context


def test_async_interleaving_keeps_run_scoped_counts() -> None:
    """Interleaved tasks do not share a process-level turn count"""

    async def create_turns(telemetry: RunTelemetry, session: str) -> list[int]:
        """Start turns across task suspension points"""
        identities = []
        for _ in range(2):
            await asyncio.sleep(0)
            identities.append(telemetry.start_turn(session_id=session).context["turn"])
        return identities

    async def run() -> tuple[list[int], list[int]]:
        """Run two independent telemetry owners concurrently"""
        return await asyncio.gather(
            create_turns(RunTelemetry(sink=EventSink()), "a"),
            create_turns(RunTelemetry(sink=EventSink()), "b"),
        )

    assert asyncio.run(run()) == [[1, 2], [1, 2]]


def test_round_gap_and_call_summaries_share_turn_context_and_end_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Emit round, gap, API, tool, and terminal metrics under one shared turn context"""
    ticks = iter([10.0, 11.0, 15.5, 18.5])
    monkeypatch.setattr("necli.application.agent.telemetry.time.monotonic", lambda: next(ticks))
    sink = EventSink()
    telemetry = RunTelemetry(sink=sink)
    stats = telemetry.start_turn(session_id="session")
    stats.start_round()
    stats.add_api_call(duration=0.5, ttfb=0.1, input_tokens=4, output_tokens=2)
    stats.add_tool_call(duration=0.25)
    stats.end_round(round_time=1.0)
    stats.start_round()
    stats.end_round(round_time=0.5)
    telemetry.end_turn(stats=stats, status="cancelled")
    kinds = [event.kind for event in sink.events]
    assert "round.gap.slow" in kinds
    assert "agent.api.summary" in kinds
    assert "agent.tool.summary" in kinds
    assert sink.events[-1].values["status"] == "cancelled"
    round_start_events = [event for event in sink.events if event.kind == "agent.round.start"]
    assert [event.context["round"] for event in round_start_events] == [1, 2]
    assert all(
        event.context == stats.context
        for event in sink.events
        if event.kind == "necli.application.agent.turn.end"
    )
    assert sink.events[-1].values["api_calls"] == 1


def test_turn_end_carries_error_status() -> None:
    """Preserve an error terminal status in the turn end event"""
    sink = EventSink()
    telemetry = RunTelemetry(sink=sink)
    stats = telemetry.start_turn(session_id="session")
    telemetry.end_turn(stats=stats, status="error")
    assert sink.events[-1].values["status"] == "error"
