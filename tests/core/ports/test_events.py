from necli.core.models.events import AgentEvent
from necli.core.ports.events import CompositeEventSink


def test_composite_sink_delivers_in_order() -> None:
    """Checks ordered sink fan-out"""
    received = []

    class Sink:
        """Collect delivered events"""

        def __init__(self, name: str) -> None:
            """Initialize the sink name"""
            self.name = name

        def emit(self, event: AgentEvent) -> None:
            """Collect one event"""
            received.append(self.name)

    CompositeEventSink(sinks=(Sink("first"), Sink("second"))).emit(event=AgentEvent())
    assert received == ["first", "second"]
