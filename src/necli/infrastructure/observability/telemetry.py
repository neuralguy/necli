from necli.core.models.telemetry import TelemetryEvent
from necli.infrastructure.configuration.logger import info, warning


class LoguruTelemetrySink:
    """Records structured telemetry through the project logger"""

    def record(self, *, event: TelemetryEvent) -> None:
        """Log an event using its structured values and turn context"""
        fields = event.context | event.values
        if event.kind == "round.gap.slow":
            warning(event_name=event.kind, **fields)
        else:
            info(event_name=event.kind, **fields)
