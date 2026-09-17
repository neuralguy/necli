"""Execute plan commands through the shared tool runtime.

Functions:
    execute_plan - Applies one plan command to the active agent context and reports its outcome
"""

from agent.context import get_current_context
from agent.events import PlanUpdated, dispatch_event
from agent.planner import (
    apply_plan_command,
    delete_plan_file,
    plan_command_from_args,
    save_plan_file,
)
from tools.runtime.models import ToolCall, ToolResult


def execute_plan(call: ToolCall) -> ToolResult:
    """Apply one plan command to the active agent context and report its outcome"""
    context = get_current_context()

    if context is None:
        return ToolResult(
            name=call.tool_name,
            status="error",
            output="Plan commands require an active agent context",
            exit_code=1,
            command=call.command,
        )

    outcome = apply_plan_command(
        plan=context.plan,
        command=plan_command_from_args(args=call.args),
    )

    if not outcome.changed:
        return ToolResult(
            name=call.tool_name,
            status="error",
            output=outcome.message,
            exit_code=1,
            command=call.command,
        )

    context.plan = outcome.plan

    if context.plan is not None:
        if context.plan.is_complete:
            delete_plan_file(plan_dir=context.effective_plan_dir)
        else:
            save_plan_file(plan=context.plan, plan_dir=context.effective_plan_dir)

        dispatch_event(
            sink=context.event_handler,
            event=PlanUpdated(
                plan=context.plan,
                action=outcome.action,
                focus_index=outcome.focus_index,
            ),
        )

    return ToolResult(
        name=call.tool_name,
        status="ok",
        output=outcome.message,
        command=call.command,
    )
