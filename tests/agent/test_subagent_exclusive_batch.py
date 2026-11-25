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
from tests.agent.explicit_services import make_run
from tests.agent.test_stream_request import make_context


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ok", "error"])
@pytest.mark.parametrize("position", [0, 1, 2])
async def test_subagent_discards_other_tools_regardless_of_order_or_failure(tmp_path, status, position):
    """Execute only delegation while preserving result identities for discarded calls"""
    context = AgentContext(working_dir=str(tmp_path))
    executed = []

    class Executor:
        """Record operations that cross the actual execution boundary"""

        async def execute(self, *, call, working_directory):
            """Return the configured delegation outcome"""
            executed.append(call.tool_name)
            return ToolResult(name=call.tool_name, status=status, output="delegation result")

    context.tool_executor = Executor()
    context.tool_catalog = SimpleNamespace(get=lambda *, name: None)
    calls = [ToolCall(command=name, tool_name=name, id=name) for name in ("create_file", "shell")]
    calls.insert(position, ToolCall(command="subagent", tool_name="subagent", id="delegate"))
    results = await execute_and_show_async(calls=calls, event_handler=context.event_handler, context=context)
    assert executed == ["subagent"]
    delegated_result = results[calls.index(next(call for call in calls if call.tool_name == "subagent"))]
    assert delegated_result.status == status
    assert [result.source_call_id for result in results] == [call.id for call in calls]

    for call, result in zip(calls, results, strict=True):
        if call.tool_name != "subagent":
            assert result.status == "error"
            assert "Discarded" in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("delegate_first", [False, True])
async def test_stream_executes_confirmed_tools_before_later_delegation(tmp_path, delegate_first):
    """Exercise real streaming acquisition and batch execution with delayed tool deltas"""
    context, _ = make_context(tmp_path=tmp_path)
    executed = []
    shell = ToolCall(command="shell", tool_name="shell", args={"command": "unused"}, id="shell")
    delegate = ToolCall(command="subagent", tool_name="subagent", args={"prompt": "work"}, id="delegate")
    calls = [shell, delegate]

    if delegate_first:
        calls = [delegate, shell]

    class Conversation:
        """Pause between sealed calls to expose speculative execution"""

        async def events(self, *, request):
            """Yield complete tool deltas before the authoritative response"""
            for index, call in enumerate(calls):
                yield ToolCallDelta(index=index, id=call.id, name=call.tool_name, args_chunk=json.dumps(obj=call.args), confirmed=True)

                for _ in range(5):
                    await asyncio.sleep(delay=0)

                expected = []

                if any(previous.tool_name == "shell" for previous in calls[:index + 1]):
                    expected.append("shell")

                assert executed == expected

            yield Completed(message=ModelMessage(role="assistant", content="", tool_calls=tuple(calls)))

    class Executor:
        """Reject accidental execution before the complete response"""

        async def execute(self, *, call, working_directory):
            """Record actual delegation execution"""
            executed.append(call.tool_name)
            return ToolResult(name=call.tool_name, status="ok", output="scheduled")

    conversation = Conversation()
    run = make_run(context=context, conversation=conversation)
    context.tool_executor = Executor()
    descriptors = [ToolDescriptor(
        name=name, description="Test tool", input_schema={}, category="test",
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="inline"),
    ) for name in ("shell", "subagent")]
    descriptors[1] = ToolDescriptor(
        name="subagent", description="Test delegation", input_schema={}, category="test",
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="after_stream"),
    )
    context.tool_catalog = SimpleNamespace(get=lambda *, name: next(descriptor for descriptor in descriptors if descriptor.name == name))
    adapter = StreamRequestAdapter(
        conversation=conversation, canonical_request=ModelRequest(messages=(), system_prompt=""),
        ctx=context, model="test",
    )

    try:
        response = await adapter.request(schemas=descriptors, iteration=1)
        assert executed == ["shell"]
        assert len(adapter.execution_state.inline_results) == 1
        assert len(response.tool_calls) == 2
        results = await execute_and_show_async(calls=calls, event_handler=context.event_handler, context=context)
        assert executed == ["shell", "subagent"]
        assert len(results) == 2
    finally:
        run.runtime.background.close()
