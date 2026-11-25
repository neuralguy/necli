from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from necli.application.agent.turn import AgentTurn
from necli.core.models.agent import TurnState
from necli.core.models.agent_exceptions import TurnStateError


async def succeed() -> str:
    """Return a successful turn result"""
    return "ok"


def make_turn(operation: Callable[[], Awaitable[str]]) -> AgentTurn:
    """Create a turn with no external interruption"""
    return AgentTurn(operation=operation, is_interrupted=lambda: False)


def test_run_returns_result_and_records_lifecycle_states():
    """Record the lifecycle of a successful turn"""
    turn = make_turn(succeed)
    result = asyncio.run(turn.run())

    assert result.state is TurnState.COMPLETED
    assert result.text == "ok"
    assert result.interrupted is False
    assert turn.history[:3] == [TurnState.CREATED, TurnState.PREPARING, TurnState.REQUESTING_MODEL]
    assert turn.history[-2:] == [TurnState.FINALIZING, TurnState.COMPLETED]


def test_transition_to_disallowed_state_raises_state_error():
    """Reject a transition that skips required states"""
    turn = make_turn(succeed)

    with pytest.raises(TurnStateError):
        turn.transition_to(next_state=TurnState.COMPLETED)


def test_completed_turn_rejects_further_transition():
    """Reject transitions after a turn completes"""
    turn = make_turn(succeed)
    asyncio.run(turn.run())

    with pytest.raises(TurnStateError):
        turn.transition_to(next_state=TurnState.PREPARING)


def test_cancelled_operation_marks_turn_interrupted():
    """Mark a cancelled operation as interrupted"""
    async def cancelled() -> str:
        """Cancel the turn operation"""
        raise asyncio.CancelledError()

    turn = make_turn(cancelled)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(turn.run())

    assert turn.state is TurnState.INTERRUPTED


def test_failing_operation_marks_turn_failed():
    """Mark a failing operation as failed"""
    async def failing() -> str:
        """Fail the turn operation"""
        raise RuntimeError("boom")

    turn = make_turn(failing)

    with pytest.raises(RuntimeError):
        asyncio.run(turn.run())

    assert turn.state is TurnState.FAILED


def test_interrupt_flag_terminates_turn_interrupted():
    """Mark a turn interrupted when the interruption flag is set"""
    async def text_result() -> str:
        """Return a normal text result"""
        return "text"

    turn = AgentTurn(operation=text_result, is_interrupted=lambda: True)
    result = asyncio.run(turn.run())

    assert result.state is TurnState.INTERRUPTED
    assert result.interrupted is True


def test_interruption_marker_text_terminates_turn_interrupted():
    """Recognize interruption marker text as an interrupted turn"""
    async def marker() -> str:
        """Return the interruption marker"""
        return "[Interrupted]"

    turn = make_turn(marker)
    result = asyncio.run(turn.run())

    assert result.state is TurnState.INTERRUPTED
    assert result.interrupted is True
