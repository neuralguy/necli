from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable
from contextlib import contextmanager

from necli.application.model_request_scope import model_request_scope
from necli.core.models.agent_exceptions import TurnStateError
from necli.core.models.agent import TokenUsage, TurnResult, TurnState

_ALLOWED_TRANSITIONS = {
    TurnState.CREATED: {TurnState.PREPARING},
    TurnState.PREPARING: {TurnState.REQUESTING_MODEL, TurnState.INTERRUPTED, TurnState.FAILED},
    TurnState.REQUESTING_MODEL: {
        TurnState.PROCESSING_RESPONSE,
        TurnState.EXECUTING_TOOLS,
        TurnState.WAITING_BACKGROUND,
        TurnState.INTERRUPTED,
        TurnState.FAILED,
    },
    TurnState.PROCESSING_RESPONSE: {
        TurnState.REQUESTING_MODEL,
        TurnState.EXECUTING_TOOLS,
        TurnState.WAITING_BACKGROUND,
        TurnState.FINALIZING,
        TurnState.INTERRUPTED,
        TurnState.FAILED,
    },
    TurnState.EXECUTING_TOOLS: {
        TurnState.WAITING_BACKGROUND,
        TurnState.REQUESTING_MODEL,
        TurnState.PROCESSING_RESPONSE,
        TurnState.FINALIZING,
        TurnState.INTERRUPTED,
        TurnState.FAILED,
    },
    TurnState.WAITING_BACKGROUND: {
        TurnState.REQUESTING_MODEL,
        TurnState.PROCESSING_RESPONSE,
        TurnState.FINALIZING,
        TurnState.INTERRUPTED,
        TurnState.FAILED,
    },
    TurnState.FINALIZING: {TurnState.COMPLETED, TurnState.INTERRUPTED, TurnState.FAILED},
    TurnState.COMPLETED: set(),
    TurnState.INTERRUPTED: set(),
    TurnState.FAILED: set(),
}


_CURRENT_TURN: contextvars.ContextVar[AgentTurn | None] = contextvars.ContextVar(
    "agent_turn", default=None
)


@contextmanager
def use_agent_turn(turn: AgentTurn):
    """Activate a turn for the enclosing execution context"""
    token = _CURRENT_TURN.set(turn)
    try:
        yield turn
    finally:
        _CURRENT_TURN.reset(token)


def current_agent_turn() -> AgentTurn | None:
    """Return the turn active in the current execution context"""
    return _CURRENT_TURN.get()


class AgentTurn:
    """Owns the lifecycle and terminal state of exactly one user turn"""

    def __init__(
        self,
        operation: Callable[[], Awaitable[str]],
        is_interrupted: Callable[[], bool],
        routing_state: dict[str, list[dict]] | None = None,
    ) -> None:
        """Store the operation and interruption callback for the turn"""
        self._operation = operation
        self._is_interrupted = is_interrupted
        self.state = TurnState.CREATED
        self.history: list[TurnState] = [self.state]

        if routing_state is None:
            routing_state = {}

        self.routing_state = routing_state

    def transition_to(self, next_state: TurnState) -> None:
        """Move the turn to a permitted lifecycle state"""
        if next_state not in _ALLOWED_TRANSITIONS[self.state]:
            raise TurnStateError(f"invalid turn transition: {self.state.name} -> {next_state.name}")

        self.state = next_state
        self.history.append(next_state)

    def request_model(self) -> None:
        """Record model-request processing when not already recorded"""
        if self.state is TurnState.REQUESTING_MODEL:
            return

        self.transition_to(next_state=TurnState.REQUESTING_MODEL)

    def process_response(self) -> None:
        """Record model-response processing when not already recorded"""
        if self.state is TurnState.PROCESSING_RESPONSE:
            return

        self.transition_to(next_state=TurnState.PROCESSING_RESPONSE)

    def execute_tools(self) -> None:
        """Record tool execution when not already recorded"""
        if self.state is TurnState.EXECUTING_TOOLS:
            return

        self.transition_to(next_state=TurnState.EXECUTING_TOOLS)

    def wait_background(self) -> None:
        """Record background-task waiting when not already recorded"""
        if self.state is TurnState.WAITING_BACKGROUND:
            return

        self.transition_to(next_state=TurnState.WAITING_BACKGROUND)

    def _terminate(self, state: TurnState) -> None:
        """Move the turn to its requested terminal state"""
        if self.state in (TurnState.COMPLETED, TurnState.INTERRUPTED, TurnState.FAILED):
            return

        if state is TurnState.COMPLETED:
            if self.state is TurnState.REQUESTING_MODEL:
                self.process_response()

            self.transition_to(next_state=TurnState.FINALIZING)
            self.transition_to(next_state=TurnState.COMPLETED)
            return

        self.transition_to(next_state=state)

    async def run(self) -> TurnResult:
        """Execute the turn operation and return its outcome"""
        self.transition_to(next_state=TurnState.PREPARING)
        self.transition_to(next_state=TurnState.REQUESTING_MODEL)

        try:
            async with model_request_scope():
                text = await self._operation()

            interrupted = text == "[Interrupted]" or self._is_interrupted()

            if interrupted:
                self._terminate(state=TurnState.INTERRUPTED)
            elif self.state is not TurnState.WAITING_BACKGROUND:
                self._terminate(state=TurnState.COMPLETED)

            return TurnResult(
                text=text,
                state=self.state,
                usage=TokenUsage(),
                interrupted=interrupted,
            )
        except asyncio.CancelledError:
            if TurnState.INTERRUPTED in _ALLOWED_TRANSITIONS[self.state]:
                self._terminate(state=TurnState.INTERRUPTED)

            raise
        except Exception:
            if TurnState.FAILED in _ALLOWED_TRANSITIONS[self.state]:
                self._terminate(state=TurnState.FAILED)

            raise


def mark_model_request() -> None:
    """Record a model request on the active turn"""
    turn = current_agent_turn()

    if turn is not None:
        turn.request_model()


def mark_response_processing() -> None:
    """Record response processing on the active turn"""
    turn = current_agent_turn()

    if turn is not None:
        turn.process_response()


def mark_tool_execution() -> None:
    """Record tool execution on the active turn"""
    turn = current_agent_turn()

    if turn is not None:
        turn.execute_tools()


def mark_background_wait() -> None:
    """Record background waiting on the active turn"""
    turn = current_agent_turn()

    if turn is not None:
        turn.wait_background()
