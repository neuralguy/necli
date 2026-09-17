"""Constructs tool calls and detects repeated successful calls between agent rounds.

Functions:
    native_tool_calls_to_calls - Converts normalized provider calls into executable tool calls.

    build_repeat_tool_notice - Warns when a successful call is repeated in the next round.
"""

from __future__ import annotations

from prompts.context import REPEAT_TOOL_NOTICE
from tools.runtime.models import ToolCall


def native_tool_calls_to_calls(native_calls: list[dict]) -> list[ToolCall]:
    """Convert normalized provider calls into executable tool calls."""
    calls: list[ToolCall] = []
    for provider_call in native_calls:
        name = provider_call["name"]
        args = provider_call["args"]
        command = args.get("command", "") if name == "shell" else name
        calls.append(
            ToolCall(
                command=command,
                tool_name=name,
                args=args,
                id=provider_call.get("id") or "",
            )
        )

    return calls


def build_repeat_tool_notice(
    previous_executed: list[tuple[ToolCall, bool]] | None,
    calls: list[ToolCall],
) -> str:
    """Warn when a successful call is repeated in the immediately following round."""
    if not calls or not previous_executed:
        return ""

    repeated_successfully = any(
        succeeded
        and call.tool_name == previous_call.tool_name
        and call.command == previous_call.command
        and call.args == previous_call.args
        for call in calls
        for previous_call, succeeded in previous_executed
    )
    if repeated_successfully:
        return REPEAT_TOOL_NOTICE

    return ""
