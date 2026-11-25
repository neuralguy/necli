from contextlib import nullcontext
from dataclasses import replace
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.messages import prepare_tool_result
from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.application.workspace_context import use_working_dir
from necli.core.models.agent_events import ActivityChanged, ToolFinished, ToolStarted
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.files.create_file import TOOL
from necli.infrastructure.tools.finish import TOOL as FINISH
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT


@pytest.fixture
def runtime(tmp_path):
    """Build an isolated execution adapter with observable collaborators"""
    registry = ToolRegistry()
    handler = Mock(return_value=ToolResult(name="echo", status="ok", output="done"))
    tool = RegisteredTool(
        descriptor=ToolDescriptor(
            name="echo",
            description="Echo",
            category="test",
            input_schema={
                "type": "object",
                "properties": {"count": {"type": "integer", "default": 1}},
                "additionalProperties": False,
            },
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.AGENT}),
                scheduling="serial",
                stream_phase="inline",
            ),
        ),
        handler=handler,
        permission_assessor=Mock(
            return_value=PermissionRequest(risk=RiskAssessment(level="read_only"), operation="echo")
        ),
    )
    registry.register(tool=tool)
    settings = Mock()
    settings.get.return_value = []
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    permissions = SimpleNamespace(decide=AsyncMock(return_value=PermissionDecision(allowed=True)))
    hooks = Mock()
    hooks.run.return_value = {}
    events = Mock()
    diagnostics = Mock()
    cancellation = Mock()
    binding = Mock()
    context = Mock(side_effect=lambda **kwargs: nullcontext())
    executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        permission_policy=permissions,
        hooks=hooks,
        event_sink=events,
        diagnostics=diagnostics,
        cancellation_factory=Mock(return_value=cancellation),
        mode=AgentMode.AGENT,
        handler_context=context,
        bind_cancellation=binding,
    )
    return SimpleNamespace(
        registry=registry,
        tool=tool,
        handler=handler,
        settings=settings,
        executor=executor,
        permissions=permissions,
        hooks=hooks,
        events=events,
        diagnostics=diagnostics,
        cancellation=cancellation,
        binding=binding,
        context=context,
        directory=tmp_path,
        call=ToolCall(tool_name="echo", command="echo", args={"count": "2"}, id="call-1"),
    )


@pytest.mark.asyncio
async def test_model_output_is_prepared_before_tool_finished(runtime):
    """Publish the same shortened output that the next model request will reuse"""
    output = "complete tool output\n" * 4000
    runtime.handler.return_value = ToolResult(name="echo", status="ok", output=output)
    cache = ResultCache()
    runtime.executor.prepare_result = lambda *, result: prepare_tool_result(result=result, result_cache=cache)
    observed = []

    def capture(*, event):
        """Capture model output at the synchronous presentation boundary"""
        if isinstance(event, ToolFinished):
            observed.append(event.result.model_output)

    runtime.events.emit.side_effect = capture
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert observed == [result.model_output]
    assert result.output == output
    assert len(result.model_output) < len(output)
    assert "expand via call expand_tool_result" in result.model_output


@pytest.mark.asyncio
async def test_sync_dispatch(runtime):
    """Check synchronous dispatch uses a worker and emits complete lifecycle facts"""
    threads = []

    def handler(*, call):
        """Record the worker thread and normalized handler input"""
        threads.append(get_ident())
        assert call.args == {"count": 2}
        return ToolResult(name="echo", status="ok", output="done")

    runtime.registry.register(tool=replace(runtime.tool, handler=handler))
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert threads != [get_ident()]
    assert result.status == "ok"
    assert result.source_call_id == "call-1"
    assert result.elapsed >= 0
    runtime.context.assert_called_once_with(
        working_directory=runtime.directory, cancellation=runtime.cancellation
    )
    assert [entry.kwargs["event"] for entry in runtime.hooks.run.call_args_list] == [
        "PreToolUse",
        "PostToolUse",
    ]
    events = [entry.kwargs["event"] for entry in runtime.events.emit.call_args_list]
    assert isinstance(events[0], ToolStarted)
    finished = next(event for event in events if isinstance(event, ToolFinished))
    assert finished.result is result
    assert finished.elapsed_seconds == result.elapsed
    assert events[-1] == ActivityChanged(activity="idle")
    assert [entry.kwargs["cancellation"] for entry in runtime.binding.call_args_list] == [
        runtime.cancellation,
        None,
    ]
    runtime.diagnostics.transcript.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("args, expected", [({"text": "Hello"}, "Hello"), ({}, ""), ({"text": ""}, ""), ({"text": None}, "")])
async def test_finish_returns_optional_text_without_tool_presentation(runtime, args, expected):
    """Execute completion without publishing tool activity or tool result events"""
    runtime.registry.register(tool=FINISH)
    call = ToolCall(tool_name="finish", command="finish", args=args, id="end")
    result = await runtime.executor.execute(call=call, working_directory=runtime.directory)
    assert result.output == expected
    assert result.status == "ok"
    runtime.events.emit.assert_not_called()
    runtime.diagnostics.transcript.assert_called_once()


@pytest.mark.asyncio
async def test_async_dispatch(runtime):
    """Check asynchronous handlers execute directly in the loop thread"""
    threads = []

    async def handler(*, call):
        """Record the asynchronous execution thread"""
        threads.append(get_ident())
        return ToolResult(name=call.tool_name, status="ok", output="async")

    runtime.registry.register(tool=replace(runtime.tool, handler=handler))
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "async"
    assert threads == [get_ident()]


@pytest.mark.asyncio
async def test_awaitable_dispatch(runtime):
    """Check a synchronous factory can return an awaitable result"""

    async def finish():
        """Produce the awaited tool result"""
        return ToolResult(name="echo", status="ok", output="awaited")

    runtime.registry.register(tool=replace(runtime.tool, handler=lambda *, call: finish()))
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "awaited"
    assert runtime.context.call_count == 2


@pytest.mark.parametrize(
    "rejection, expected",
    [
        ("unknown", "Unknown tool 'ghost'. Available tools: echo, finish"),
        ("disabled", "Tool 'echo' is disabled"),
        ("mode", "Tool 'echo' is not available in planning mode. Available tools: finish"),
        ("availability", "Tool 'echo' is not available in agent mode. Available tools: finish"),
        ("arguments", "Invalid arguments for echo at $.count: 'bad' is not of type 'integer'"),
    ],
)
@pytest.mark.asyncio
async def test_rejected_calls(runtime, rejection, expected):
    """Check rejected calls stop before permissions, hooks and dispatch"""
    runtime.registry.register(tool=FINISH)

    if rejection == "unknown":
        runtime.call.tool_name = "ghost"
    elif rejection == "disabled":
        runtime.settings.get.return_value = ["echo"]
    elif rejection == "mode":
        runtime.executor.mode = AgentMode.PLANNING
    elif rejection == "availability":
        runtime.registry.register(tool=replace(runtime.tool, available=lambda: False))
    else:
        runtime.call.args = {"count": "bad"}

    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "error"
    assert result.exit_code == 1
    assert result.output == expected
    assert result.source_call_id == runtime.call.id
    runtime.handler.assert_not_called()
    runtime.permissions.decide.assert_not_called()
    runtime.hooks.run.assert_not_called()
    runtime.binding.assert_not_called()


@pytest.mark.asyncio
async def test_execute_resolves_only_the_requested_schema_until_catalog_is_needed(runtime):
    """Use live mode, registration and availability without projecting unrelated tools on success"""
    echo_available = Mock(return_value=True)
    echo_schema = Mock(side_effect=[
        {"properties": {"count": {"type": "integer", "default": 2}}},
        {"properties": {"count": {"type": "string", "default": "swarm"}}},
    ])
    other_available = Mock(return_value=True)
    other_schema = Mock(return_value={"type": "object"})
    runtime.registry.register(tool=replace(runtime.tool, available=echo_available, mode_schema=echo_schema))
    runtime.registry.register(tool=replace(
        runtime.tool, descriptor=replace(runtime.tool.descriptor, name="other"),
        available=other_available, mode_schema=other_schema,
    ))
    runtime.call.args = {}

    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "ok"
    assert runtime.call.args == {"count": 2}
    echo_schema.assert_called_once_with(mode="agent")

    runtime.executor.mode = AgentMode.SWARM
    runtime.call.args = {}
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "ok"
    assert runtime.call.args == {"count": "swarm"}
    echo_schema.assert_called_with(mode="swarm")

    runtime.registry.register(tool=replace(runtime.tool, descriptor=replace(
        runtime.tool.descriptor, input_schema={"properties": {"count": {"default": 3}}},
    ), available=echo_available))
    runtime.call.args = {}
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "ok"
    assert runtime.call.args == {"count": 3}
    other_available.assert_not_called()
    other_schema.assert_not_called()

    echo_available.reset_mock()
    echo_available.return_value = False
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "Tool 'echo' is not available in swarm mode. Available tools: other"
    echo_available.assert_called_once_with()
    other_available.assert_called_once_with()
    other_schema.assert_called_once_with(mode="swarm")


@pytest.mark.parametrize("count", [1, 3])
def test_optional_null_phase_brief_is_treated_as_omitted(count):
    """Normalize optional nulls inside required phase and task containers"""
    args = {"phases": [{"brief": None, "tasks": [
        {"label": "inspect", "prompt": "Inspect code", "role": "scout", "acceptance": None}
        for _ in range(count)
    ]}]}
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=SUBAGENT.descriptor)
    assert error is None
    tasks, _ = build_subagent_task_specs(args=normalized)
    assert len(tasks) == count
    assert all(task.brief == "" and task.acceptance == [] for task in tasks)
    assert args["phases"][0]["brief"] is None
    assert args["phases"][0]["tasks"][0]["acceptance"] is None


@pytest.mark.parametrize("brief", [None, "", "   "])
def test_large_phase_still_requires_nonempty_brief(brief):
    """Reject absent or blank shared contracts when a phase requires one"""
    args = {"phases": [{"brief": brief, "tasks": [
        {"label": "inspect", "prompt": "Inspect code", "role": "scout"} for _ in range(4)
    ]}]}
    _, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=SUBAGENT.descriptor)
    assert error is not None
    assert "brief" in error


def test_required_null_is_not_removed():
    """Keep required null containers so validation reports their invalid type"""
    args = {"phases": None}
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=SUBAGENT.descriptor)
    assert normalized["phases"] is None
    assert "not of type" in error


@pytest.mark.asyncio
async def test_invalid_subagent_emits_finished_without_dispatch(runtime):
    """Publish schema rejection without starting tool execution"""
    runtime.registry.register(tool=SUBAGENT)
    runtime.executor.mode = AgentMode.SWARM
    call = ToolCall(tool_name="subagent", command="", args={"phases": []}, id="invalid-subagent")

    result = await runtime.executor.execute(call=call, working_directory=runtime.directory)

    assert result.status == "error"
    runtime.events.emit.assert_called_once()
    event = runtime.events.emit.call_args.kwargs["event"]
    assert isinstance(event, ToolFinished)
    assert event.result is result
    assert event.elapsed_seconds == 0.0
    runtime.permissions.decide.assert_not_called()
    runtime.hooks.run.assert_not_called()
    runtime.binding.assert_not_called()


@pytest.mark.asyncio
async def test_invalid_control_call_keeps_tool_presentation_hidden(runtime):
    """Preserve control-tool suppression when schema validation rejects input"""
    runtime.registry.register(tool=FINISH)
    result = await runtime.executor.execute(
        call=ToolCall(tool_name="finish", command="", args={"text": []}), working_directory=runtime.directory,
    )
    assert result.status == "error"
    runtime.events.emit.assert_not_called()


@pytest.mark.asyncio
async def test_permission_denial(runtime):
    """Check a permission denial stops the execution lifecycle"""
    runtime.permissions.decide.return_value = PermissionDecision(allowed=False, reason="denied")
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "[permission denied] denied"
    assert result.status == "error" and result.source_call_id == runtime.call.id
    emitted = [entry.kwargs["event"] for entry in runtime.events.emit.call_args_list]
    assert isinstance(emitted[0], ToolStarted)
    assert isinstance(emitted[1], ToolFinished)
    assert emitted[1].result is result
    assert runtime.diagnostics.transcript.call_args.kwargs["values"]["permission_denied"]
    runtime.handler.assert_not_called()
    runtime.hooks.run.assert_not_called()


@pytest.mark.asyncio
async def test_permission_exemption(runtime):
    """Check tools without permission requirements execute without a decision"""
    runtime.registry.register(tool=replace(runtime.tool, permission_required=False))
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "ok"
    runtime.permissions.decide.assert_not_called()


@pytest.mark.asyncio
async def test_pre_hook_block(runtime):
    """Check a blocking pre-hook returns its reason without dispatch"""
    runtime.hooks.run.return_value = {"blocked": True, "block_reason": "blocked"}
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "blocked"
    assert result.exit_code == 2
    runtime.handler.assert_not_called()
    runtime.binding.assert_not_called()


@pytest.mark.asyncio
async def test_post_hook_context(runtime):
    """Check post-hook context is appended and handler timing is retained"""
    runtime.hooks.run.side_effect = [{}, {"context_text": "extra"}]
    runtime.handler.return_value = ToolResult(name="echo", status="ok", output="done", elapsed=0.5)
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.output == "done\n\n[hook] extra"
    assert result.elapsed == 0.5


@pytest.mark.asyncio
async def test_handler_exception(runtime):
    """Check handler exceptions become diagnosed results with lifecycle cleanup"""
    runtime.handler.side_effect = RuntimeError("kaput")
    result = await runtime.executor.execute(call=runtime.call, working_directory=runtime.directory)
    assert result.status == "error"
    assert result.output == "Internal tool error: RuntimeError: kaput"
    assert result.source_call_id == runtime.call.id
    assert any(
        entry.kwargs["event_name"] == "tool.error"
        for entry in runtime.diagnostics.record.call_args_list
    )
    runtime.binding.assert_called_with(cancellation=None)


@pytest.mark.asyncio
async def test_real_file_handler(runtime):
    """Check the real file handler receives workspace binding and preserves file effects"""
    runtime.registry.register(tool=TOOL)
    runtime.context.side_effect = lambda *, working_directory, cancellation: use_working_dir(
        path=str(working_directory)
    )
    call = ToolCall(
        tool_name="create_file",
        command="create_file",
        args={"path": "made.txt", "content": "body"},
        id="file-1",
    )
    result = await runtime.executor.execute(call=call, working_directory=runtime.directory)
    assert result.status == "ok"
    assert (runtime.directory / "made.txt").read_text(encoding="utf-8") == "body"
    assert result.effects[0].kind == "create"
    assert result.source_call_id == "file-1"
