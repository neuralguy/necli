from __future__ import annotations

import asyncio

import pytest

from necli.application.agent.turn import AgentTurn
from necli.core.models.agent import TurnState
from necli.core.models.agent_exceptions import TurnStateError


def _turn(operation=None) -> AgentTurn:
    """Build one turn around a trivial operation"""

    async def operation_impl() -> str:
        """Return one trivial operation result"""
        return "ok"

    if operation is None:
        return AgentTurn(operation=operation_impl, is_interrupted=lambda: False)

    return AgentTurn(operation=operation, is_interrupted=lambda: False)


def test_valid_transition_path_completes():
    """Assert the created turn completes through its permitted states"""
    turn = _turn()
    result = asyncio.run(turn.run())

    assert result.state is TurnState.COMPLETED
    assert result.text == "ok"
    assert turn.history[:3] == [TurnState.CREATED, TurnState.PREPARING, TurnState.REQUESTING_MODEL]
    assert turn.history[-2:] == [TurnState.FINALIZING, TurnState.COMPLETED]


def test_invalid_transition_raises():
    """Assert an out-of-order transition raises the state error"""
    turn = _turn()

    with pytest.raises(TurnStateError):
        turn.transition_to(next_state=TurnState.COMPLETED)


def test_terminal_states_absorb_repeated_transitions():
    """Assert terminal states reject further transitions"""
    turn = _turn()
    asyncio.run(turn.run())

    with pytest.raises(TurnStateError):
        turn.transition_to(next_state=TurnState.PREPARING)


def test_cancelled_operation_marks_interrupted():
    """Assert a cancelled operation terminates the turn interrupted"""

    async def cancelled() -> str:
        """Raise the cancellation inside the operation"""
        raise asyncio.CancelledError()

    turn = _turn(operation=cancelled)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(turn.run())

    assert turn.state is TurnState.INTERRUPTED


def test_failing_operation_marks_failed():
    """Assert a failing operation terminates the turn failed"""

    async def failing() -> str:
        """Raise one runtime error inside the operation"""
        raise RuntimeError("boom")

    turn = _turn(operation=failing)

    with pytest.raises(RuntimeError):
        asyncio.run(turn.run())

    assert turn.state is TurnState.FAILED


def test_operation_text_marks_interrupted():
    """Assert the interruption marker terminates the turn interrupted"""

    async def interrupted() -> str:
        """Return the interruption marker as operation text"""
        return "[Interrupted]"

    turn = AgentTurn(operation=interrupted, is_interrupted=lambda: True)
    result = asyncio.run(turn.run())

    assert result.state is TurnState.INTERRUPTED
    assert result.interrupted is True
