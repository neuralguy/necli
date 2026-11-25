from necli.application.agent.telemetry import RunTelemetry
from necli.infrastructure.observability.telemetry import LoguruTelemetrySink
from necli.infrastructure.observability.loguru_sink import LoguruDiagnosticSink


def create_telemetry() -> RunTelemetry:
    """Create run-scoped telemetry with a structured logging sink"""
    return RunTelemetry(sink=LoguruTelemetrySink())


def create_diagnostics() -> LoguruDiagnosticSink:
    """Create the configured diagnostic sink"""
    return LoguruDiagnosticSink()
