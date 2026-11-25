from contextlib import contextmanager, nullcontext

import pytest

from necli.application.diagnostics import (
    correlate,
    emit,
    span,
    transcript_agent,
    transcript_user,
    use_diagnostics,
)
from necli.infrastructure.configuration.logger import _get_ctx
from necli.infrastructure.observability.loguru_sink import LoguruDiagnosticSink


class RecordingSink:
    """Capture diagnostic operations"""

    def __init__(self):
        """Initialize observations"""
        self.events = []

    def record(self, *, level, event_name, message, values):
        """Record an event"""
        self.events.append((level, event_name, message, dict(values)))

    @contextmanager
    def span(self, *, event_name, values):
        """Record span entry and exit"""
        self.events.append(("span.start", event_name, "", dict(values)))

        try:
            yield
        finally:
            self.events.append(("span.end", event_name, "", dict(values)))

    def scope(self):
        """Supply an inert correlation scope"""
        return nullcontext()

    def correlate(self, *, values):
        """Record correlation values"""
        self.events.append(("correlate", "", "", dict(values)))

    def transcript(self, *, role, payload, values):
        """Record transcript content"""
        self.events.append((role, "transcript", payload, dict(values)))


def test_explicit_sinks_remain_independent():
    """Keep calls bound to their arguments even inside another sink's scope"""
    outer = RecordingSink()
    inner = RecordingSink()

    with use_diagnostics(sink=inner):
        emit(sink=outer, level="info", event_name="outer")
        emit(sink=inner, level="error", event_name="inner")

    assert [event[1] for event in outer.events] == ["outer"]
    assert [event[1] for event in inner.events] == ["inner"]


def test_operations_reach_sink():
    """Forward events, spans, correlation and transcripts to the explicit sink"""
    sink = RecordingSink()
    correlate(sink=sink, values={"request": 7})
    emit(sink=sink, level="warning", event_name="event", message="notice", values={"field": 2})

    with span(sink=sink, event_name="operation", values={"count": 1}):
        pass

    transcript_user(sink=sink, payload="hello", request_id=7)
    transcript_agent(
        sink=sink,
        payload="answer",
        cache_tokens=1,
        input_tokens=2,
        tools_num=3,
        request_id=7,
        provider="p",
        model="m",
    )
    assert [event[0] for event in sink.events] == [
        "correlate",
        "warning",
        "span.start",
        "span.end",
        "user",
        "agent",
    ]
    assert sink.events[-2][2:] == ("hello", {"request_id": 7})
    assert sink.events[-1][2:] == (
        "answer",
        {
            "cache_tokens": 1,
            "input_tokens": 2,
            "tools_num": 3,
            "request_id": 7,
            "provider": "p",
            "model": "m",
        },
    )


def test_sink_is_required():
    """Reject diagnostic operations without a composed sink"""
    with pytest.raises(TypeError):
        emit(level="info", event_name="unbound")


def test_loguru_sink_restores_correlation_context():
    """Restore the previous logging context after diagnostic scope exit"""
    sink = LoguruDiagnosticSink()

    with sink.scope():
        sink.correlate(values={"request": 31})
        assert _get_ctx().request == 31

    assert _get_ctx().request == 0

