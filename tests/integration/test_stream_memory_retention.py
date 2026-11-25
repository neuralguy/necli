import gc
import tracemalloc

from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.core.models.agent_events import (
    ModelResponseReceived,
    RoundProgressEvent,
    StreamChunkReceived,
)
from necli.core.ports.events import CompositeEventSink
from necli.interfaces.headless.projection import HeadlessProjection


def test_stream_snapshots_are_released_after_delivery() -> None:
    """Release intermediate text and reasoning while retaining completed reports"""
    projection = HeadlessProjection()
    sink = CompositeEventSink(sinks=(TypedEventRecorder(), projection))
    gc.collect()
    tracemalloc.start()

    try:
        for index in range(3000):
            text = "response " * index
            sink.emit(event=StreamChunkReceived(text=text, kind="text"))
            sink.emit(event=StreamChunkReceived(text=text, kind="reasoning"))
            sink.emit(event=RoundProgressEvent(kind="stream", text=text, index=1))

        sink.emit(event=ModelResponseReceived(text="complete answer", usage={"input_tokens": 7, "output_tokens": 4}))
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert retained < 1000000
    assert peak < 2000000
    assert projection.responses == [{"text": "complete answer", "input_tokens": 7, "cache_read_tokens": 0, "output_tokens": 4}]
