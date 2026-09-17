"""Tracks turn and round lifecycles for structured logging.

Objects:
    _turn_counter - Allocates correlation identifiers for turns in this process

Classes:
    TurnStats - Accumulates metrics for one user turn
        end_round - Records the end time used to detect slow gaps between rounds
        add_api_call - Accumulates API request metrics
        add_tool_call - Accumulates tool execution metrics
        summary - Returns the metrics emitted when a turn ends

Functions:
    start_turn - Creates turn metrics and binds its correlation context
    start_round - Records and binds a new round within a turn
    end_round - Records a round completion and logs its duration
    end_turn - Logs final turn metrics and removes stale correlation fields
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from config.logger import bind, info, unbind, warning


@dataclass
class TurnStats:
    """Accumulates metrics for one user turn from message to final response"""

    start_time: float = field(default_factory=time.monotonic)
    rounds: int = 0
    api_calls: int = 0
    api_time: float = 0.0
    api_ttfb_total: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    tool_time: float = 0.0
    _last_round_end: float = 0.0

    def end_round(self) -> None:
        """Record the end time and report a slow gap from the previous round"""
        now = time.monotonic()

        if self._last_round_end > 0:
            gap = now - self._last_round_end

            if gap > 2.0:
                warning(event_name="round.gap.slow", gap=gap, round=self.rounds)

        self._last_round_end = now

    def add_api_call(
        self,
        duration: float,
        ttfb: float,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        """Record metrics for one API request"""
        self.api_calls += 1
        self.api_time += duration
        self.api_ttfb_total += ttfb
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens

    def add_tool_call(self, duration: float) -> None:
        """Record metrics for one tool execution"""
        self.tool_calls += 1
        self.tool_time += duration

    def summary(self) -> dict[str, Any]:
        """Return metrics for the completed turn"""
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


_turn_counter = 0


def start_turn(session_id: str = "") -> TurnStats:
    """Create metrics and bind correlation context for a user turn"""
    global _turn_counter
    _turn_counter += 1

    bind(session=session_id, turn=_turn_counter, round=0)
    stats = TurnStats()

    if not session_id:
        session_id = "<none>"

    info(event_name="agent.turn.start", session=session_id)
    return stats


def start_round(stats: TurnStats) -> None:
    """Record and bind a new round within the current turn"""
    stats.rounds += 1
    bind(round=stats.rounds)
    info(event_name="agent.round.start", round=stats.rounds)


def end_round(stats: TurnStats, round_time: float) -> None:
    """Record the current round completion and log its duration"""
    stats.end_round()
    info(event_name="agent.round.end", round=stats.rounds, duration=round_time)


def end_turn(stats: TurnStats) -> None:
    """Log final metrics and remove stale correlation context fields"""
    summary = stats.summary()
    info(event_name="agent.turn.end", **summary)

    unbind("round", "request")
