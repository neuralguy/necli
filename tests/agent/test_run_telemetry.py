import asyncio
from pathlib import Path
from types import SimpleNamespace

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.runner import AgentRun
from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.telemetry import RunTelemetry
from necli.application.diagnostics import NullDiagnosticSink, use_diagnostics
from necli.core.models.agent import ModelSelection, TurnResult, TurnState
from necli.core.models.telemetry import TelemetryEvent
from tests.agent.subagents.helpers import collaborators
from tests.agent.test_agent_run_injection_and_lifecycle import RecordingServices


class RecordingTelemetrySink:
    """Capture structured telemetry events"""

    def __init__(self) -> None:
        """Initialize an empty event list"""
        self.events = []

    def record(self, *, event: TelemetryEvent) -> None:
        """Append a recorded telemetry event"""
        self.events.append(event)


class RuntimeHarness:
    """Supply runtime owners for one test run"""

    def __init__(self, sink: RecordingTelemetrySink) -> None:
        """Compose isolated services"""
        self.telemetry = RunTelemetry(sink=sink)
        self.services = RecordingServices()
        self.runtime = AgentRuntime(
            model_gateway=None,
            background=self.services,
            event_sink=self.services,
            tool_catalog=self.services,
            tool_executor=self.services,
            diagnostics=NullDiagnosticSink(),
            telemetry=self.telemetry,
        )


def test_turn_events_pair_for_success_error_and_cancellation(tmp_path: Path) -> None:
    """Pair turn start and end events for each outcome and restore turn stats afterwards"""
    sink = RecordingTelemetrySink()
    harness = RuntimeHarness(sink)
    run = AgentRun(
        runtime=harness.runtime,
        model=ModelSelection(provider_id="test", model_id="test"),
        working_directory=tmp_path,
        conversation=SimpleNamespace(
            session=None,
            activate=lambda: use_diagnostics(sink=NullDiagnosticSink()),
            close=lambda: None,
        ),
        hooks=harness.services,
        result_cache=harness.services,
        token_counter=harness.services,
        session_notes=harness.services,
        file_state=harness.services,
        prompt_assembler=harness.services,
        prompt_builder=collaborators()["prompt_builder"],
        run_tools=lambda **values: RunToolServices(
            catalog=harness.services, executor=harness.services
        ),
        delivery=CallbackDelivery(),
        continuation=unrecorded_continuation,
    )
    outcomes = [
        TurnResult(text="ok", state=TurnState.COMPLETED),
        RuntimeError("failed"),
        asyncio.CancelledError(),
    ]

    async def execute_outcome(outcome):
        """Execute one configured turn result"""

        async def operation() -> str:
            """Return or raise the configured outcome"""
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome.text

        return await run._execute_turn(operation=operation, background=False)

    async def execute_all() -> None:
        """Execute success, failure, and cancellation turns"""
        for outcome in outcomes:
            try:
                await execute_outcome(outcome)
            except (RuntimeError, asyncio.CancelledError):
                pass

    asyncio.run(execute_all())
    boundaries = [
        (event.kind, event.values.get("status"))
        for event in sink.events
        if event.kind in {"necli.application.agent.turn.start", "necli.application.agent.turn.end"}
    ]
    assert boundaries == [
        ("necli.application.agent.turn.start", None),
        ("necli.application.agent.turn.end", "completed"),
        ("necli.application.agent.turn.start", None),
        ("necli.application.agent.turn.end", "failed"),
        ("necli.application.agent.turn.start", None),
        ("necli.application.agent.turn.end", "interrupted"),
    ]
    assert run.context._turn_stats is None
