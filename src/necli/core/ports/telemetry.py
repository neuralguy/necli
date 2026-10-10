from typing import Protocol

from necli.core.models.telemetry import TelemetryEvent


class TelemetrySink(Protocol):
    """Defines telemetry event recording"""

    def record(self, event: TelemetryEvent) -> None:
        """Records one telemetry event"""
