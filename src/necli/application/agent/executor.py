from pathlib import Path

from necli.application.agent.context import AgentContext
from necli.application.agent.turn import mark_tool_execution
from necli.core.models.agent_events import ToolBatchFinished, ToolBatchStarted, ToolCheckpoint
from necli.core.models.mode import AgentMode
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
    mode = AgentMode(value=context.mode)
    descriptors = {call.tool_name: context.tool_catalog.get(name=call.tool_name) for call in calls}
    delegations = {
        name for name, descriptor in descriptors.items()
        if descriptor is not None and descriptor.policy.delegation and mode in descriptor.policy.allowed_modes
    }
    event_handler.emit(event=ToolBatchStarted(calls=tuple(calls)))

    try:
        for call in calls:
            descriptor = descriptors[call.tool_name]
            inspecting_background = descriptor is not None and descriptor.policy.background_inspection

            if (delegations and call.tool_name not in delegations) or (context.has_running_subagents() and not inspecting_background and call.tool_name != "finish") or any(result.status == "ok" and result.data.get("wait_for_background") for result in results):
                results.append(ToolResult(
                    name=call.tool_name, status="error", exit_code=1, command=call.command,
                    source_call_id=call.id,
                    output="Discarded because this response delegates to subagents or a delegated run is active",
                ))
                continue

            mark_tool_execution()
            event_handler.emit(event=ToolCheckpoint(call=call))
            result = await context.tool_executor.execute(call=call, working_directory=Path(context.working_dir))
            result.source_call_id = call.id
            event_handler.emit(event=ToolCheckpoint(call=call, result=result))
            context.step_tracker.record(result=result, working_dir=context.working_dir, file_state=context.file_state)
            results.append(result)

            if context._turn_stats is not None and (descriptor is None or descriptor.category != "control"):
                context._turn_stats.add_tool_call(duration=result.elapsed)

        return results
    finally:
        event_handler.emit(event=ToolBatchFinished())
