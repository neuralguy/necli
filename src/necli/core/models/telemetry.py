from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TelemetryEvent:
    """Record a telemetry kind and associated values"""

    kind: str
    values: dict = field(default_factory=dict)
    context: dict = field(default_factory=dict)
