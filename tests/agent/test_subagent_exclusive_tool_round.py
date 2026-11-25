import asyncio
import json
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.core.models.agent import AgentMode
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, ToolCallDelta
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from tests.agent.test_stream_request import make_context
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT
from necli.infrastructure.tools.workflow import TOOL as WORKFLOW


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ok", "error"])
@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("tool,mode", [(SUBAGENT, "agent"), (WORKFLOW, "swarm")])
async def test_subagent_round_discards_sibling_tools_in_any_position(tmp_path, status, position, tool, mode):
    """Execute only the delegation and discard every sibling call in the same round"""
    context = AgentContext(working_dir=str(tmp_path), mode=mode)
    name = tool.descriptor.name
    executed = []

    class Executor:
        """Record every call that crosses the execution boundary"""

        async def execute(self, *, call, working_directory):
            """Return the configured delegation outcome"""
            executed.append(call.tool_name)
            return ToolResult(name=call.tool_name, status=status, output="delegation result")

    context.tool_executor = Executor()
    context.tool_catalog = SimpleNamespace(get=lambda *, name: tool.descriptor if name == tool.descriptor.name else None)
    calls = [ToolCall(command=sibling, tool_name=sibling, id=sibling) for sibling in ("create_file", "shell")]
    calls.insert(position, ToolCall(command=name, tool_name=name, id="delegate"))

    results = await execute_and_show_async(calls=calls, event_handler=context.event_handler, context=context)

    assert executed == [name]

    for call, result in zip(calls, results, strict=True):
        if call.tool_name == name:
            assert result.status == status
        else:
            assert result.status == "error"
            assert "Discarded" in result.output

        assert result.source_call_id == call.id


@pytest.mark.asyncio
@pytest.mark.parametrize("delegate_first", [False, True])
async def test_stream_executes_confirmed_inline_tools_and_defers_subagent(tmp_path, delegate_first):
    """Execute confirmed inline tools during the stream and defer delegation to the round end"""
    context, _ = make_context(tmp_path=tmp_path)
    executed = []
    shell = ToolCall(command="shell", tool_name="shell", args={"command": "unused"}, id="shell")
    delegate = ToolCall(command="subagent", tool_name="subagent", args={"prompt": "work"}, id="delegate")
    calls = [delegate, shell] if delegate_first else [shell, delegate]
    descriptors = [
        ToolDescriptor(
            name="shell", description="Test tool", input_schema={}, category="test",
            policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="inline"),
        ),
        ToolDescriptor(
            name="subagent", description="Test delegation", input_schema={}, category="test",
            policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream", delegation=True),
        ),
    ]
    descriptors_by_name = {descriptor.name: descriptor for descriptor in descriptors}

    class Conversation:
        """Seal each call through a confirmed delta before completing the response"""

        async def events(self, *, request):
            """Yield confirmed deltas, let speculative execution run, then complete"""
            for index, call in enumerate(calls):
                yield ToolCallDelta(index=index, id=call.id, name=call.tool_name, args_chunk=json.dumps(obj=call.args), confirmed=True)

                for _ in range(5):
                    await asyncio.sleep(delay=0)

                assert executed == [sealed.tool_name for sealed in calls[: index + 1] if sealed.tool_name == "shell"]

            yield Completed(message=ModelMessage(role="assistant", content="", tool_calls=tuple(calls)))

    class Executor:
        """Record every call that crosses the execution boundary"""

        async def execute(self, *, call, working_directory):
            """Return a completed outcome for the executed call"""
            executed.append(call.tool_name)
            return ToolResult(name=call.tool_name, status="ok", output="scheduled")

    context.tool_executor = Executor()
    context.tool_catalog = SimpleNamespace(get=lambda *, name: descriptors_by_name.get(name))
    adapter = StreamRequestAdapter(
        conversation=Conversation(), canonical_request=ModelRequest(messages=(), system_prompt=""),
        ctx=context, model="test",
    )

    response = await adapter.request(schemas=descriptors, iteration=1)

    assert executed == ["shell"]
    assert len(adapter.execution_state.inline_results) == 1
    assert len(response.tool_calls) == 2

    results = await execute_and_show_async(calls=calls, event_handler=context.event_handler, context=context)

    assert executed == ["shell", "subagent"]

    for call, result in zip(calls, results, strict=True):
        if call.tool_name == "subagent":
            assert result.status == "ok"
        else:
            assert result.status == "error"
            assert "Discarded" in result.output

        assert result.source_call_id == call.id
