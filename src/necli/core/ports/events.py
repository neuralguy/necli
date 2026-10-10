from collections.abc import Sequence
from typing import Protocol

from necli.core.models.events import AgentEvent


class EventSink(Protocol):
    """Defines the synchronous boundary for agent event delivery"""

    def emit(self, event: AgentEvent) -> None:
        """Delivers one event"""


class NullEventSink:
    """Discard events when no presentation is configured"""

    def emit(self, event: AgentEvent) -> None:
        """Discard one event"""
        return None


class CompositeEventSink:
    """Deliver each event to an ordered collection of sinks"""

    def __init__(self, sinks: Sequence[EventSink]) -> None:
        """Initialize the ordered sink collection"""
        self.sinks = sinks

    def emit(self, event: AgentEvent) -> None:
        """Deliver one event to each sink in order"""
        for sink in self.sinks:
            sink.emit(event=event)
