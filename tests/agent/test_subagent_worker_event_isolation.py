from types import SimpleNamespace

import pytest

from necli.bootstrap.subagents import make_subagent_worker_resources
from necli.core.models.agent_events import RoundProgressEvent, ToolFinished, ToolStarted
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from tests.agent.test_stream_request import make_context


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
