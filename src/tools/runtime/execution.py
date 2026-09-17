"""Validate and execute tool calls independently of the user interface

Functions:
    execute_tool_call - Validates a tool call and coordinates hooks, dispatch, timing, logging, and error conversion
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from config.logger import debug, log_tool_call, logger, payload_preview
from config.logger import warning as log_warning
from tools.runtime.models import ToolCall, ToolResult


def execute_tool_call(
    call: ToolCall,
    catalog: Mapping[str, Callable[[ToolCall], ToolResult]],
    enabled: Callable[[str], bool],
    validate: Callable[[str, dict], tuple[dict, str | None]],
    run_pre_tool_hooks: Callable[[ToolCall], ToolResult | None],
    run_post_tool_hooks: Callable[[ToolCall, ToolResult], None],
) -> ToolResult:
    """Validate and execute one tool call synchronously."""

    def _logged(result: ToolResult) -> ToolResult:
        log_tool_call(call.tool_name, call.args, result.output)
        return result

    if not enabled(call.tool_name):
        return _logged(
            ToolResult(
                name=call.tool_name,
                status="error",
                output=f"Tool '{call.tool_name}' is disabled. Enable it with the /tools command",
                exit_code=1,
                command=call.command,
            )
        )

    handler = catalog.get(call.tool_name)
    if handler is None:
        logger.warning(
            f"execute_call: unknown tool '{call.tool_name}' (args_keys={list(call.args.keys())})"
        )
        return _logged(
            ToolResult(
                name=call.tool_name,
                status="error",
                output=(
                    f"Unknown tool '{call.tool_name}'. Available tools: {', '.join(sorted(catalog))}"
                ),
                exit_code=1,
                command=call.command,
            )
        )

    normalized, validation_error = validate(call.tool_name, call.args)
    if validation_error is not None:
        logger.warning(f"execute_call: invalid arguments for {call.tool_name}: {validation_error}")
        return _logged(
            ToolResult(
                name=call.tool_name,
                status="error",
                output=validation_error,
                exit_code=1,
                command=call.command,
            )
        )

    call.args = normalized
    blocked = run_pre_tool_hooks(call)
    if blocked is not None:
        return _logged(blocked)

    started = time.monotonic()
    try:
        result = handler(call)
    except Exception as error:
        logger.opt(exception=True).warning(
            f"tool {call.tool_name} raised {type(error).__name__}: {error}"
        )
        return _logged(
            ToolResult(
                name=call.tool_name,
                status="error",
                output=f"Internal tool error: {type(error).__name__}: {error}",
                exit_code=1,
                command=call.command,
                elapsed=time.monotonic() - started,
            )
        )

    if not result.elapsed:
        result.elapsed = time.monotonic() - started

    if result.status == "error":
        log_warning(
            "tool.error",
            tool=call.tool_name,
            exit_code=result.exit_code,
            output_preview=payload_preview(text=result.output),
        )
    else:
        debug(
            "tool.success",
            tool=call.tool_name,
            output_chars=len(result.output),
        )

    run_post_tool_hooks(call, result)
    return _logged(result)
