from __future__ import annotations

import json

from necli.core.models.tools import ToolCall


def tool_call_identity(call: ToolCall) -> tuple[str, str]:
    """Build a stable identity for tool-call deduplication"""
    try:
        args_key = json.dumps(obj=call.args, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        args_key = str(call.args)

    return call.tool_name, args_key


def native_tool_calls_to_calls(native_calls: list[dict]) -> list[ToolCall]:
    """Convert normalized provider calls into executable tool calls"""
    calls: list[ToolCall] = []

    for provider_call in native_calls:
        name = provider_call["name"]
        args = provider_call["args"]

        if name == "shell":
            command = args.get("command", "")
        else:
            command = name

        calls.append(
            ToolCall(
                command=command,
                tool_name=name,
                args=args,
                id=provider_call.get("id") or "",
            )
        )

    return calls
