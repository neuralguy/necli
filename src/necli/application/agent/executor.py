from pathlib import Path

from necli.application.agent.context import AgentContext
from necli.core.models.agent_events import ToolBatchFinished, ToolBatchStarted
from necli.application.agent.turn import mark_tool_execution
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import EventSink


async def execute_and_show_async(
    calls: list[ToolCall],
    event_handler: EventSink,
    *,
    context: AgentContext,
) -> list[ToolResult]:
    """Execute through the turn executor that owns permissions and call lifecycle"""
    results = []
    event_handler.emit(event=ToolBatchStarted(calls=tuple(calls)))

    try:
        for call in calls:
            mark_tool_execution()
            result = await context.tool_executor.execute(call=call, working_directory=Path(context.working_dir))
            result.source_call_id = call.id
            context.step_tracker.record(result=result, working_dir=context.working_dir, file_state=context.file_state)
            results.append(result)

            descriptor = context.tool_catalog.get(name=call.tool_name)

            if context._turn_stats is not None and (descriptor is None or descriptor.category != "control"):
                context._turn_stats.add_tool_call(duration=result.elapsed)

        return results
    finally:
        event_handler.emit(event=ToolBatchFinished())
