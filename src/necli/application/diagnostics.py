from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any

from necli.core.ports.diagnostics import DiagnosticSink


class NullDiagnosticSink:
    """Discard diagnostics when explicitly selected by composition"""

    def record(
        self, *, level: str, event_name: str, message: str, values: Mapping[str, Any]
    ) -> None:
        """Discard one diagnostic event"""

    def span(self, *, event_name: str, values: Mapping[str, Any]):
        """Return an inert span"""
        return nullcontext()

    def scope(self):
        """Return an inert diagnostics scope"""
        return nullcontext()

    def correlate(self, *, values: Mapping[str, Any]) -> None:
        """Discard correlation data"""

    def transcript(self, *, role: str, payload: str, values: Mapping[str, Any]) -> None:
        """Discard one transcript entry"""


@contextmanager
def use_diagnostics(*, sink: DiagnosticSink) -> Iterator[None]:
    """Enter the explicit sink's correlation scope without binding a service"""
    with sink.scope():
        yield


def emit(
    *,
    sink: DiagnosticSink,
    level: str,
    event_name: str,
    message: str = "",
    values: Mapping[str, Any] | None = None,
) -> None:
    """Record a diagnostic event through the supplied sink"""
    sink.record(level=level, event_name=event_name, message=message, values=values or {})


@contextmanager
def span(
    *, sink: DiagnosticSink, event_name: str, values: Mapping[str, Any] | None = None
) -> Iterator[None]:
    """Measure an operation through the supplied sink"""
    with sink.span(event_name=event_name, values=values or {}):
        yield


def correlate(*, sink: DiagnosticSink, values: Mapping[str, Any]) -> None:
    """Bind correlation data to the supplied sink"""
    sink.correlate(values=values)


def transcript_user(*, sink: DiagnosticSink, payload: str, request_id: int | None = None) -> None:
    """Record a user API transcript entry"""
    sink.transcript(role="user", payload=payload, values={"request_id": request_id})


def transcript_agent(
    *,
    sink: DiagnosticSink,
    payload: str,
    cache_tokens: int,
    input_tokens: int,
    tools_num: int,
    request_id: int,
    provider: str,
    model: str,
) -> None:
    """Record an agent API transcript entry"""
    sink.transcript(
        role="agent",
        payload=payload,
        values={
            "cache_tokens": cache_tokens,
            "input_tokens": input_tokens,
            "tools_num": tools_num,
            "request_id": request_id,
            "provider": provider,
            "model": model,
        },
    )
