from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any, Protocol


class DiagnosticSink(Protocol):
    """Records diagnostics without coupling callers to a logging backend"""

    def record(
        self, *, level: str, event_name: str, message: str, values: Mapping[str, Any]
    ) -> None:
        """Records one diagnostic event"""

    def span(self, *, event_name: str, values: Mapping[str, Any]) -> AbstractContextManager[None]:
        """Measures one diagnostic operation"""

    def scope(self) -> AbstractContextManager[None]:
        """Restores backend correlation state when the diagnostics scope exits"""

    def correlate(self, *, values: Mapping[str, Any]) -> None:
        """Binds correlation values to the current execution context"""

    def transcript(self, *, role: str, payload: str, values: Mapping[str, Any]) -> None:
        """Records one API transcript entry"""
