from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from necli.core.models.telemetry import TelemetryEvent
from necli.core.ports.telemetry import TelemetrySink


@dataclass
class TurnStats:
    """Accumulates metrics and emits turn events through its owning run"""

    owner: RunTelemetry
    context: dict[str, Any]
    start_time: float = field(default_factory=lambda: time.monotonic())
    rounds: int = 0
    api_calls: int = 0
    api_time: float = 0.0
    api_ttfb_total: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    tool_time: float = 0.0
    _last_round_end: float | None = None

    def start_round(self) -> None:
        """Start a round and emit its lifecycle event"""
        self.owner.start_round(stats=self)

    def end_round(self, *, round_time: float) -> None:
        """End the current round and emit its duration and any slow gap"""
        self.owner.end_round(stats=self, round_time=round_time)

    def add_api_call(
        self, *, duration: float, ttfb: float, input_tokens: int, output_tokens: int
    ) -> None:
        """Accumulate metrics for one API request"""
        self.api_calls += 1
        self.api_time += duration
        self.api_ttfb_total += ttfb
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.owner._record(
            kind="agent.api.summary",
            values={
                "duration": duration,
                "ttfb": ttfb,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
            context=self.context,
        )

    def add_tool_call(self, *, duration: float) -> None:
        """Accumulate metrics for one tool execution"""
        self.tool_calls += 1
        self.tool_time += duration
        self.owner._record(
            kind="agent.tool.summary",
            values={
                "duration": duration,
                "tool_calls": self.tool_calls,
                "tool_time": self.tool_time,
            },
            context=self.context,
        )

    def summary(self) -> dict[str, Any]:
        """Return the current turn metrics"""
        total_duration = time.monotonic() - self.start_time
        local_overhead = total_duration - self.api_time - self.tool_time
        return {
            "duration": total_duration,
            "rounds": self.rounds,
            "api_calls": self.api_calls,
            "api_time": self.api_time,
            "api_ttfb_total": self.api_ttfb_total,
            "tool_calls": self.tool_calls,
            "tool_time": self.tool_time,
            "local_overhead": max(0.0, local_overhead),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


class NullTelemetrySink:
    """Discards telemetry events for callers without a composed sink"""

    def record(self, event: TelemetryEvent) -> None:
        """Discard one telemetry event"""


class RunTelemetry:
    """Owns a run-local turn counter and telemetry sink"""

    def __init__(self, sink: TelemetrySink) -> None:
        """Create a run telemetry owner with an explicit sink"""
        self.sink = sink
        self._turn_counter = 0

    def _record(self, *, kind: str, values: dict[str, Any], context: dict[str, Any]) -> None:
        """Record one structured event with its turn context"""
        self.sink.record(
            event=TelemetryEvent(kind=kind, values=dict(values), context=dict(context))
        )

    def start_turn(self, *, session_id: str) -> TurnStats:
        """Start a turn and return metrics carrying its telemetry context"""
        self._turn_counter += 1
        context = {"session": session_id or "<none>", "turn": self._turn_counter, "round": 0}
        stats = TurnStats(owner=self, context=context)
        self._record(
            kind="necli.application.agent.turn.start",
            values={"session": context["session"]},
            context=context,
        )
        return stats

    def start_round(self, *, stats: TurnStats) -> None:
        """Start a round and emit its lifecycle event"""
        stats.rounds += 1
        stats.context["round"] = stats.rounds
        self._record(
            kind="agent.round.start", values={"round": stats.rounds}, context=stats.context
        )

    def end_round(self, *, stats: TurnStats, round_time: float) -> None:
        """End a round and report its duration and any slow inter-round gap"""
        now = time.monotonic()

        if stats._last_round_end is not None:
            gap = now - stats._last_round_end

            if gap > 2.0:
                self._record(
                    kind="round.gap.slow",
                    values={"gap": gap, "round": stats.rounds},
                    context=stats.context,
                )

        stats._last_round_end = now
        self._record(
            kind="agent.round.end",
            values={"round": stats.rounds, "duration": round_time},
            context=stats.context,
        )

    def end_turn(self, *, stats: TurnStats, status: str) -> None:
        """End a turn and emit status and accumulated metrics"""
        self._record(
            kind="necli.application.agent.turn.end",
            values={"status": status, **stats.summary()},
            context=stats.context,
        )
