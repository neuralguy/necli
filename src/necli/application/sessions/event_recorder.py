from __future__ import annotations

from necli.core.models.events import AgentEvent


class TypedEventRecorder:
    """Record the event identities and order without presentation dependencies."""

    def __init__(self) -> None:
        self._events: list[AgentEvent] = []

    def emit(self, *, event: AgentEvent) -> None:
        """Record a canonical event without formatting or modifying it."""
        self._events.append(event)

    @property
    def events(self) -> tuple[AgentEvent, ...]:
        """Expose an immutable snapshot, not the writable event collection."""
        return tuple(self._events)
