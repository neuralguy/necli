from types import SimpleNamespace

import pytest

from necli.bootstrap.subagents import make_subagent_worker_resources
from necli.core.models.agent_events import RoundProgressEvent, ToolFinished, ToolStarted
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from tests.agent.explicit_services import make_run
from tests.agent.test_stream_request import ScriptedConversation, make_context


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_sink", [False, True])
async def test_worker_tool_events_never_reach_parent_waiting_view(tmp_path, explicit_sink):
    """Exercise the composed child executor without leaking tool or activity events to its parent"""
    context, parent_events = make_context(tmp_path=tmp_path)
    run = make_run(context=context, conversation=ScriptedConversation(scripts=[]))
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
    control = SimpleNamespace(cancel_scope=SimpleNamespace())
    context.waiting_for_background = True
    context.event_handler.emit(event=RoundProgressEvent(kind="waiting"))
    _, _, executor_factory = make_subagent_worker_resources(
        context=context, registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default),
        hooks=SimpleNamespace(run=lambda **kwargs: {}), diagnostics=context.diagnostics,
        background_process_control=None, model_gateway=None,
        worker_event_sink=worker_sink,
    )

    try:
        executor = executor_factory(control=control, role="scout")
        result = await executor.execute(call=ToolCall(command="read", tool_name="read", id="worker-read"), working_directory=tmp_path)
        assert result.status == "ok"
        assert result.output == "worker output"
        assert context.waiting_for_background
        assert len(parent_events) == 1
        assert parent_events[0].kind == "waiting"

        if explicit_sink:
            assert any(isinstance(event, ToolStarted) for event in child_events)
            assert any(isinstance(event, ToolFinished) for event in child_events)
        else:
            assert child_events == []
    finally:
        run.runtime.background.close()
