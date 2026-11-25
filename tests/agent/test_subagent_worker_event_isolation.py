from types import SimpleNamespace

import pytest

from necli.bootstrap.subagents import make_subagent_worker_resources
from necli.core.models.agent_events import RoundProgressEvent, ToolFinished, ToolStarted
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import TOOL as EXPAND_TOOL
from tests.agent.test_stream_request import make_context


@pytest.mark.asyncio
async def test_worker_expands_its_own_output_without_cross_worker_access(tmp_path):
    """Expand the model-visible identifier using the same isolated worker executor"""
    context, _ = make_context(tmp_path=tmp_path)

    class Permissions:
        """Allow worker tool execution"""

        async def decide(self, *, request):
            """Approve the requested operation"""
            return PermissionDecision(allowed=True)

    context.permission_policy = Permissions()
    registry = ToolRegistry()
    registry.register(tool=EXPAND_TOOL)
    text = "complete worker output\n" * 4000

    def grep(*, call):
        """Return a long worker result"""
        return ToolResult(name=call.tool_name, status="ok", output=text)

    registry.register(tool=RegisteredTool(
        descriptor=ToolDescriptor(
            name="grep", description="Search", input_schema={"type": "object", "properties": {}}, category="filesystem",
            policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="inline", allowed_roles=frozenset({"implement"})),
        ),
        handler=grep, permission_assessor=lambda *, call: None, permission_required=False,
    ))
    _, _, factory = make_subagent_worker_resources(
        context=context, registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default),
        hooks=SimpleNamespace(run=lambda **kwargs: {}), diagnostics=context.diagnostics,
        background_process_control=None, model_gateway=None,
    )
    first = factory(control=SimpleNamespace(cancel_scope=SimpleNamespace()), role="implement")
    second = factory(control=SimpleNamespace(cancel_scope=SimpleNamespace()), role="implement")
    result = await first.execute(call=ToolCall(command="grep", tool_name="grep"), working_directory=tmp_path)
    result_id = result.model_output.split('expand via call expand_tool_result {"id": "')[1].split('"')[0]
    call = ToolCall(command="expand", tool_name="expand_tool_result", args={"id": result_id})
    expanded = await first.execute(call=call, working_directory=tmp_path)
    missing = await second.execute(call=call, working_directory=tmp_path)

    assert expanded.status == "ok"
    assert expanded.model_output == text
    assert missing.status == "error"
    assert missing.exit_code == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_sink", [False, True], ids=["null-sink", "worker-sink"])
async def test_worker_tool_events_isolated_from_parent_stream(tmp_path, explicit_sink):
    """Tool lifecycle events from the composed worker executor reach only its own sink, never the parent stream"""
    context, parent_events = make_context(tmp_path=tmp_path)
    child_events = []
    worker_sink = None

    if explicit_sink:
        worker_sink = SimpleNamespace(emit=lambda *, event: child_events.append(event))

    registry = ToolRegistry()

    async def read(*, call):
        """Return a read result through the real child execution boundary"""
        return ToolResult(name=call.tool_name, status="ok", output="worker output")

    registry.register(tool=RegisteredTool(
        descriptor=ToolDescriptor(
            name="read", description="Read", input_schema={"type": "object", "properties": {}}, category="filesystem",
            policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="inline", allowed_roles=frozenset({"scout"})),
        ),
        handler=read, permission_assessor=lambda *, call: None, permission_required=False,
    ))
    context.waiting_for_background = True
    context.event_handler.emit(event=RoundProgressEvent(kind="waiting"))
    _, _, executor_factory = make_subagent_worker_resources(
        context=context, registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default),
        hooks=SimpleNamespace(run=lambda **kwargs: {}), diagnostics=context.diagnostics,
        background_process_control=None, model_gateway=None,
        worker_event_sink=worker_sink,
    )
    executor = executor_factory(control=SimpleNamespace(cancel_scope=SimpleNamespace()), role="scout")

    result = await executor.execute(call=ToolCall(command="read", tool_name="read", id="worker-read"), working_directory=tmp_path)

    assert result.status == "ok"
    assert result.output == "worker output"
    assert context.waiting_for_background
    assert [event.kind for event in parent_events] == ["waiting"]

    if explicit_sink:
        assert any(isinstance(event, ToolStarted) for event in child_events)
        assert any(isinstance(event, ToolFinished) for event in child_events)
    else:
        assert child_events == []
