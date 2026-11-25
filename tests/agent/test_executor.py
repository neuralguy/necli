import asyncio
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.turn import AgentTurn, use_agent_turn
from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.agent import AgentMode, TurnState
from necli.core.models.effects import ResourceEffect
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.finish import TOOL as FINISH
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from tests.agent.explicit_services import TestCatalog


class Policy:
    """Record permission requests and return configured decisions"""

    def __init__(self, *, allowed):
        """Store the requested permission outcome"""
        self.allowed = allowed
        self.requests = []

    async def decide(self, *, request):
        """Record a request and return its decision"""
        self.requests.append(request)
        return PermissionDecision(allowed=self.allowed, reason="User denied execution")


def execution(*, tmp_path, policy, handler=None):
    """Construct a concrete adapter with isolated registrations and ports"""
    events = []
    sink = SimpleNamespace(emit=lambda *, event: events.append(event))
    background = BackgroundSupervisor(event_sink=sink)
    context = AgentContext(working_dir=str(tmp_path), event_handler=sink)
    context.file_state = SimpleNamespace(
        capture=lambda *, working_dir, paths: {
            path: (1.0, Path(working_dir, path).stat().st_size) for path in paths
        }
    )
    registry = ToolRegistry()
    descriptor = TestCatalog().get(name="create_file")
    observed = []

    async def create(*, call):
        """Write a requested file through the explicitly bound directory"""
        observed.append(context.tool_cancel_scope)
        Path(context.working_dir, call.args["path"]).write_text(
            data=call.args["content"], encoding="utf-8"
        )
        return ToolResult(
            name=call.tool_name,
            command=call.command,
            status="ok",
            output="created",
            elapsed=25.0,
            effects=(
                ResourceEffect(
                    kind="create",
                    resource=call.args["path"],
                    metadata={"resource_type": "filesystem"},
                ),
            ),
        )

    if handler is None:
        handler = create

    registry.register(
        tool=RegisteredTool(
            descriptor=descriptor,
            handler=handler,
            permission_assessor=lambda *, call: PermissionRequest(
                operation=call.tool_name, risk=RiskAssessment(level="low")
            ),
            permission_required=True,
        )
    )
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    context.tool_catalog = catalog

    def bind(*, cancellation):
        """Bind the adapter's current cancellation source to the run"""
        context.tool_cancel_scope = cancellation

    context.tool_executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        permission_policy=policy,
        event_sink=sink,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=lambda: CancellationScope(processes=background),
        mode=AgentMode.AGENT,
        handler_context=lambda **kwargs: nullcontext(),
        bind_cancellation=bind,
    )
    return context, events, observed


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True])
async def test_permission_decisions_preserve_result_and_filesystem(tmp_path, allowed):
    """Check permission outcomes and serialized results"""
    policy = Policy(allowed=allowed)
    context, events, _ = execution(tmp_path=tmp_path, policy=policy)
    call = ToolCall(
        command="create_file",
        tool_name="create_file",
        args={"path": "made.txt", "content": "c"},
        id="call",
    )
    results = await execute_and_show_async(
        calls=[call], event_handler=context.event_handler, context=context
    )
    result = results[0]
    assert len(policy.requests) == 1
    assert result.source_call_id == "call"
    assert result.name == "create_file"
    assert result.to_dict()["command"] == "create_file"
    assert (tmp_path / "made.txt").exists() is allowed
    assert type(events[0]).__name__ == "ToolBatchStarted"
    assert type(events[-1]).__name__ == "ToolBatchFinished"

    if allowed:
        assert result.status == "ok"
        assert result.exit_code == 0
    else:
        assert result.status == "error"
        assert result.exit_code == 1
        assert "User denied execution" in result.output
        assert any(type(event).__name__ == "ToolStarted" for event in events)
        assert any(type(event).__name__ == "ToolFinished" for event in events)


@pytest.mark.asyncio
async def test_execution_events_effects_and_directory(tmp_path):
    """Check lifecycle ordering, file effects and working directory"""
    context, events, observed = execution(tmp_path=tmp_path, policy=Policy(allowed=True))

    async def operation():
        """Provide a turn operation for the executor transition check"""
        return "done"

    turn = AgentTurn(operation=operation, is_interrupted=lambda: False)
    turn.transition_to(next_state=TurnState.PREPARING)
    turn.transition_to(next_state=TurnState.REQUESTING_MODEL)

    with use_agent_turn(turn=turn):
        results = await execute_and_show_async(
            calls=[
                ToolCall(
                    command="create_file",
                    tool_name="create_file",
                    args={"path": "tracked.txt", "content": "content"},
                )
            ],
            event_handler=context.event_handler,
            context=context,
        )

    assert turn.state is TurnState.EXECUTING_TOOLS
    assert observed[0] is not None
    assert context.tool_cancel_scope is None
    assert context.step_tracker.files_changed == {"tracked.txt"}
    assert context.step_tracker.files_used == {"tracked.txt"}
    assert results[0].elapsed == 25.0
    assert [
        type(event).__name__
        for event in events
        if type(event).__name__
        in {"ToolBatchStarted", "ToolStarted", "ToolFinished", "ToolBatchFinished"}
    ] == ["ToolBatchStarted", "ToolStarted", "ToolFinished", "ToolBatchFinished"]
    assert [event.kind for event in events if type(event).__name__ == "RoundProgressEvent"] == [
        "call_started",
        "call_finished",
    ]
    assert [event.activity for event in events if type(event).__name__ == "ActivityChanged"] == [
        "tool",
        "idle",
    ]
    finished = next(event for event in events if type(event).__name__ == "ToolFinished")
    assert finished.result is results[0]
    assert finished.elapsed_seconds == 25.0


@pytest.mark.asyncio
async def test_finish_is_not_counted_as_a_work_tool(tmp_path):
    """Preserve completion checkpoints without counting finish as task work"""
    context, events, _ = execution(tmp_path=tmp_path, policy=Policy(allowed=True))
    context.tool_executor.registry.register(tool=FINISH)
    context._turn_stats = Mock()
    results = await execute_and_show_async(calls=[ToolCall(command="finish", tool_name="finish", args={"text": "Hello"}, id="end")], event_handler=context.event_handler, context=context)
    assert results[0].output == "Hello"
    context._turn_stats.add_tool_call.assert_not_called()
    assert [type(event).__name__ for event in events] == [
        "ToolBatchStarted", "ToolCheckpoint", "ToolCheckpoint", "ToolBatchFinished",
    ]
    assert events[1].result is None
    assert events[2].result is results[0]


@pytest.mark.asyncio
async def test_unknown_tool_skips_permission(tmp_path):
    """Reject unknown names without evaluating permissions"""
    policy = Policy(allowed=True)
    context, _, _ = execution(tmp_path=tmp_path, policy=policy)
    results = await execute_and_show_async(
        calls=[ToolCall(command="ghost", tool_name="ghost")],
        event_handler=context.event_handler,
        context=context,
    )
    assert results[0].status == "error"
    assert "Unknown tool 'ghost'" in results[0].output
    assert policy.requests == []


@pytest.mark.asyncio
async def test_policy_failure_finishes_batch(tmp_path):
    """Propagate policy failures while closing the batch"""

    async def decide(*, request):
        """Fail at the actual permission boundary"""
        raise ValueError("policy failure")

    context, events, _ = execution(tmp_path=tmp_path, policy=SimpleNamespace(decide=decide))

    with pytest.raises(ValueError, match="policy failure"):
        await execute_and_show_async(
            calls=[ToolCall(command="create_file", tool_name="create_file", args={})],
            event_handler=context.event_handler,
            context=context,
        )

    assert [type(event).__name__ for event in events] == [
        "ToolBatchStarted", "ToolCheckpoint", "ToolBatchFinished",
    ]


@pytest.mark.asyncio
async def test_cancellation_finishes_batch(tmp_path):
    """Propagate cancellation while closing the batch"""
    entered = asyncio.Event()

    async def decide(*, request):
        """Wait at the permission boundary until cancelled"""
        entered.set()
        await asyncio.Event().wait()

    context, events, _ = execution(tmp_path=tmp_path, policy=SimpleNamespace(decide=decide))
    task = asyncio.create_task(
        coro=execute_and_show_async(
            calls=[ToolCall(command="create_file", tool_name="create_file", args={})],
            event_handler=context.event_handler,
            context=context,
        )
    )
    await entered.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert [type(event).__name__ for event in events] == [
        "ToolBatchStarted", "ToolCheckpoint", "ToolBatchFinished",
    ]


@pytest.mark.asyncio
async def test_handler_error_restores_activity(tmp_path):
    """Return handler errors and restore execution activity"""

    async def fail(*, call):
        """Raise at the actual handler boundary"""
        raise RuntimeError("handler failed")

    context, events, _ = execution(tmp_path=tmp_path, policy=Policy(allowed=True), handler=fail)
    results = await execute_and_show_async(
        calls=[ToolCall(command="create_file", tool_name="create_file", args={})],
        event_handler=context.event_handler,
        context=context,
    )
    assert results[0].status == "error"
    assert "handler failed" in results[0].output
    assert [event.activity for event in events if type(event).__name__ == "ActivityChanged"] == [
        "tool",
        "idle",
    ]
    assert context.tool_cancel_scope is None
