from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from necli.infrastructure.configuration.logger import (
    bind,
    correlation_scope,
    debug,
    error,
    info,
    log_api_agent,
    log_api_user,
    log_span,
    log_tool_call,
    warning,
)


class LoguruDiagnosticSink:
    """Records diagnostics through the configured project logging policy"""

    def record(
        self, *, level: str, event_name: str, message: str, values: Mapping[str, Any]
    ) -> None:
        """Emits one structured diagnostic event"""
        fields = dict(values)

        if message:
            fields["message"] = message

        emitter = {"debug": debug, "info": info, "warning": warning, "error": error}[level.lower()]
        emitter(event_name=event_name, **fields)

    @contextmanager
    def span(self, *, event_name: str, values: Mapping[str, Any]) -> Iterator[None]:
        """Measures one operation using the project span logger"""
        with log_span(event_name, **values):
            yield

    def scope(self):
        """Restore logging correlation state when the diagnostics scope exits"""
        return correlation_scope()

    def correlate(self, *, values: Mapping[str, Any]) -> None:
        """Binds correlation values to the project logging context"""
        bind(**values)

    def transcript(self, *, role: str, payload: str, values: Mapping[str, Any]) -> None:
        """Writes one API transcript entry using its established payload policy"""
        if role == "user":
            log_api_user(full_text=payload, request_id=values.get("request_id"))
        elif role == "agent":
            log_api_agent(
                full_text=payload,
                cache_tokens=values["cache_tokens"],
                input_tokens=values["input_tokens"],
                tools_num=values["tools_num"],
                request_id=values["request_id"],
                provider=values["provider"],
                model=values["model"],
            )
        elif role == "tool":
            # Tool diagnostics have a different schema from agent usage and
            # must never be passed to the agent transcript formatter.
            log_tool_call(
                tool_name=str(values.get("tool") or "tool"),
                args=values.get("args"),
                output=payload,
                request_id=values.get("request_id"),
            )
        else:
            raise ValueError(f"Unsupported transcript role: {role}")
