import asyncio
from types import SimpleNamespace

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.events import NullEventSink


def test_tool_execution_is_counted_once():
    """Verify one executed tool contributes one turn metric"""
    stats = SimpleNamespace(
        tool_calls=0,
        add_tool_call=lambda *, duration: setattr(stats, "tool_calls", stats.tool_calls + 1),
    )
    context = AgentContext(working_dir=".", event_handler=NullEventSink())
    context._turn_stats = stats
    descriptor = ToolDescriptor(
        name="probe",
        description="Probe tool",
        input_schema={"type": "object"},
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="serial", stream_phase="inline"
        ),
        category="test",
    )
    class Catalog:
        def get(self, *, name):
            """Return the descriptor only for its registered name"""
            if name == descriptor.name:
                return descriptor

            return None

    context.tool_catalog = Catalog()
    result = ToolResult(name="probe", status="ok", output="ok", elapsed=0.01)

    class Executor:
        async def execute(self, *, call, working_directory):
            """Return the recorded result for the expected call"""
            assert call.tool_name == "probe"
            assert working_directory.is_dir()
            return result

    context.tool_executor = Executor()
    call = ToolCall(command="", tool_name="probe", args={}, id="probe-1")

    async def execute():
        """Execute the tool and check its result"""
        results = await execute_and_show_async(
            calls=[call],
            event_handler=NullEventSink(),
            context=context,
        )
        assert len(results) == 1
        assert results[0] is result
        assert results[0].source_call_id == "probe-1"
        assert results[0].output == "ok"

    asyncio.run(execute())

    assert stats.tool_calls == 1
