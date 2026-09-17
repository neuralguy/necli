"""Executes tool calls, permission checks, status updates, and terminal presentation.

Constants:
    _TOOL_ZONE - Names the shell dynamic area used for an executing tool indicator
    _WRITE_TIME_RE - Matches a numeric write-duration marker embedded in a tool subtitle

Functions:
    _extract_write_time - Returns the streamed write duration recorded in a subtitle
    _working_detail - Builds a short Working status description from tool arguments
    _execution_error - Converts an executor boundary failure into a tool error result
    _raise_tool_zone - Displays the delayed shell indicator for a running tool
    _clear_tool_zone - Removes the shell indicator for a completed tool
    _show_poll_result - Renders answered poll prompts in the terminal
    _execute_single - Executes one call and publishes its result
    _execute_single_safe - Preserves the tool-result contract when execution infrastructure fails
    _scan_group_indices - Finds batches of read and grep calls eligible for combined presentation
    execute_and_show_async - Executes an ordered tool batch without blocking the event loop
    _execute_and_show_async_impl - Runs the batch inside its telemetry span
    _run_in_context - Runs one synchronous tool invocation in its copied context and cancellation scope
"""

import asyncio
import contextvars
import re
import time
from collections.abc import Callable
from functools import partial

from rich.panel import Panel
from rich.text import Text

import tools
from agent.context import get_current_context
from agent.events import ToolFinished, ToolStarted, dispatch_event
from agent.turn import mark_tool_execution
from commands.permission_prompt import confirm_tool_call_sync
from config.i18n import format_duration
from config.logger import SLOW_TOOL_THRESHOLD, info, log_span, log_tool_call, logger, warning
from config.permissions import get_decision
from config.themes import t
from tools.runtime.cancellation import CancellationScope, use_cancellation_scope
from tools.runtime.registry import TOOL_REGISTRY
from ui.agent.tool_view import _w, print_block, show_scan_combined, show_tool_combined
from ui.shell import get_shell

_TOOL_ZONE = "tool"

# Matches the numeric duration between @@WRITE_TIME= and @@ in a tool subtitle
_WRITE_TIME_RE = re.compile(r"@@WRITE_TIME=([\d.]+)@@")


def _extract_write_time(subtitle: str) -> float | None:
    """Return the streamed write duration recorded in a subtitle"""

    match = _WRITE_TIME_RE.search(subtitle)

    if match is None:
        return None

    try:
        return float(match.group(1))
    except ValueError:
        return None


def _working_detail(args: dict | None) -> str:
    """Build a short Working status description from tool arguments"""

    if args is None:
        return ""

    for key in ("path", "command", "prompt", "name"):
        value = args.get(key)

        if value and key == "command":
            return str(value)

        if value:
            lines = str(value).splitlines()

            if lines:
                return lines[0][:72]

    return ""


def _execution_error(call: tools.ToolCall, error: Exception) -> tools.ToolResult:
    """Convert an executor boundary failure into a tool error result"""

    logger.opt(exception=True).warning(
        f"tool execution wrapper failed for {call.tool_name}: {error}"
    )
    return tools.ToolResult(
        name=call.tool_name or "tool",
        status="error",
        output=f"Internal tool execution error: {type(error).__name__}: {error}",
        exit_code=1,
        command=call.command,
    )


def _raise_tool_zone(call: tools.ToolCall, detail: str):
    """Display the delayed shell indicator for a running tool"""

    if call.tool_name == "subagent":
        return None

    if call.tool_name == "shell":
        return None

    shell = get_shell()

    if shell is None:
        return None

    started = time.monotonic()
    name = call.tool_name or "tool"

    def frame() -> Text | str:
        """Render the current shell indicator frame"""

        elapsed = time.monotonic() - started

        if elapsed < 1.5:
            return ""

        indicator = Text()
        indicator.append("⚒︎ ", style=t("dim_text"))
        indicator.append(name, style=f"bold {t('accent')}")

        if detail:
            indicator.append(f" · {detail}", style=t("dim_text"))

        indicator.append(
            f" {format_duration(elapsed, decimal_seconds=True)}", style="dim"
        )
        return indicator

    shell.set_dynamic(key=_TOOL_ZONE, renderable=frame)
    return shell


def _clear_tool_zone(shell) -> None:
    """Remove the shell indicator for a completed tool"""

    shell.clear_dynamic(key=_TOOL_ZONE)


def _show_poll_result(result: tools.ToolResult) -> None:
    """Render answered poll prompts in the terminal"""

    text = Text()

    for line in result.output.strip().split("\n"):
        if line.startswith("Q: "):
            text.append("  ❓ ", style=f"bold {t('accent')}")
            text.append(line[3:], style=f"bold {t('accent')}")
        elif line.startswith("A: "):
            text.append("  → ", style=t("success"))
            text.append(line[3:], style=f"bold {t('success')}")
            text.append("\n")

    if not text.plain.strip():
        return

    print_block(
        Panel(
            text,
            border_style=t("accent"),
            padding=(0, 1),
            width=_w(),
        )
    )


def _execute_single(
    call: tools.ToolCall,
    event_handler=None,
    subtitle: str = "",
    subtitle_factory: Callable[[tools.ToolResult], str] | None = None,
    suppress_display: bool = False,
) -> tools.ToolResult:
    """Execute one call and publish its result"""

    mark_tool_execution()

    if call.tool_name != "poll":
        if not call.tool_name.startswith("mcp__") and call.tool_name not in TOOL_REGISTRY:
            logger.warning(f"unknown tool requested: {call.tool_name} (skipping approval prompt)")
            return tools.execute_call(call=call)

        decision = get_decision(tool=call.tool_name)

        if decision == "deny":
            logger.info(f"tool {call.tool_name} denied by permission policy")
            result = tools.ToolResult(
                name=call.tool_name,
                status="error",
                output=(
                    f"Tool '{call.tool_name}' is blocked by permission settings (deny). "
                    "Manage via: /permissions"
                ),
                exit_code=1,
                command=call.command,
            )
            log_tool_call(tool_name=call.tool_name, args=call.args, output=result.output)
            return result

        if decision != "allow" and not confirm_tool_call_sync(call=call):
            logger.info(f"tool {call.tool_name} denied by permission policy")
            result = tools.ToolResult(
                name=call.tool_name,
                status="error",
                output=(
                    f"User denied execution of '{call.tool_name}'. "
                    "Take this into account and suggest an alternative"
                ),
                exit_code=1,
                command=call.command,
            )
            log_tool_call(tool_name=call.tool_name, args=call.args, output=result.output)
            return result

    context = get_current_context()
    silent_console = context is not None and context.silent_console

    if call.tool_name == "poll":
        single_line = bool(getattr(event_handler, "single_line_tools", False))

        if single_line:
            dispatch_event(sink=event_handler, event=ToolStarted(call=call, subtitle=subtitle))

        prompt_input = None

        if context is not None:
            prompt_input = context.prompt_input

        if prompt_input is not None and hasattr(prompt_input, "set_activity_status"):
            prompt_input.set_activity_status("poll")

        working = None

        if context is not None:
            working = context.working_round

        if working is not None:
            working.begin_call(call.tool_name)

        try:
            result = tools.execute_call(call=call)
        finally:
            if working is not None:
                working.finish_call(call.tool_name)

            if prompt_input is not None and hasattr(prompt_input, "set_activity_status"):
                prompt_input.set_activity_status("working")

        if single_line:
            dispatch_event(
                sink=event_handler,
                event=ToolFinished(call=call, result=result, subtitle=subtitle),
            )
        elif not silent_console:
            _show_poll_result(result=result)

        return result

    background_requested = call.tool_name == "shell" and call.args.get("background") is True

    if event_handler is not None and not background_requested:
        dispatch_event(sink=event_handler, event=ToolStarted(call=call, subtitle=subtitle))

    started = time.monotonic()
    working = None

    if context is not None:
        working = context.working_round

    detail = _working_detail(args=call.args)

    if working is not None:
        working.begin_call(call.tool_name, detail)

    zone_shell = None

    if not silent_console:
        zone_shell = _raise_tool_zone(call=call, detail=detail)

    try:
        result = tools.execute_call(call=call)
    finally:
        if zone_shell is not None:
            _clear_tool_zone(shell=zone_shell)

        if working is not None:
            working.finish_call(call.tool_name)

    result.elapsed = time.monotonic() - started
    info(
        event_name="tool.end",
        tool=call.tool_name,
        duration=result.elapsed,
        status=result.status,
        exit_code=result.exit_code,
    )

    if result.elapsed > SLOW_TOOL_THRESHOLD:
        warning(
            event_name="tool.slow",
            tool=call.tool_name,
            duration=result.elapsed,
            command=call.command[:100],
        )

    logger.info(
        f"tool_done: {call.tool_name} status={result.status} exit={result.exit_code} "
        f"elapsed={result.elapsed:.2f}s"
    )
    final_subtitle = subtitle

    if subtitle_factory is not None:
        final_subtitle = subtitle_factory(result)

    is_streamed_write = call.tool_name in {"create_file", "patch_file"}

    if call.tool_name in {"docx", "pptx"} and call.args.get("action", "").lower() in {
        "create",
        "edit",
    }:
        is_streamed_write = True

    if is_streamed_write:
        write_time = _extract_write_time(subtitle=final_subtitle)

        if write_time is not None and write_time > result.elapsed:
            result.elapsed = write_time

    background_started = background_requested and result.status == "ok"

    if not suppress_display and not background_started:
        if event_handler is not None:
            dispatch_event(
                sink=event_handler,
                event=ToolFinished(call=call, result=result, subtitle=final_subtitle),
            )
        else:
            show_tool_combined(call=call, result=result, subtitle=final_subtitle)

    if context is not None:
        context.step_tracker.record(
            call=call,
            result=result,
            working_dir=context.working_dir,
        )

    if context is not None and context.refresh_status is not None:
        context.refresh_status()

    return result


def _execute_single_safe(
    call: tools.ToolCall,
    event_handler=None,
    **kwargs,
) -> tools.ToolResult:
    """Preserve the tool-result contract when execution infrastructure fails"""

    try:
        return _execute_single(call=call, event_handler=event_handler, **kwargs)
    except Exception as error:
        return _execution_error(call=call, error=error)


def _scan_group_indices(calls: list[tools.ToolCall]) -> list[int]:
    """Find batches of read and grep calls eligible for combined presentation"""

    indices = [
        index
        for index, call in enumerate(calls)
        if call.tool_name in {"read", "grep"}
    ]

    if len(indices) < 2:
        return []

    return indices


def _run_in_context(
    context: contextvars.Context,
    cancel_scope: CancellationScope,
    function: Callable[[], tools.ToolResult],
) -> tools.ToolResult:
    """Run one synchronous tool invocation in its copied context and cancellation scope"""

    def invoke() -> tools.ToolResult:
        """Apply the cancellation scope while executing the tool invocation"""

        with use_cancellation_scope(scope=cancel_scope):
            return function()

    return context.run(invoke)


async def execute_and_show_async(
    calls: list[tools.ToolCall],
    event_handler=None,
    subtitle: str = "",
    subtitle_factory: Callable[[tools.ToolResult], str] | None = None,
) -> list[tools.ToolResult]:
    """Execute an ordered tool batch without blocking the event loop"""

    info(event_name="tools.batch.start", count=len(calls))

    with log_span(name="tools.batch", count=len(calls)):
        return await _execute_and_show_async_impl(
            calls=calls,
            event_handler=event_handler,
            subtitle=subtitle,
            subtitle_factory=subtitle_factory,
        )


async def _execute_and_show_async_impl(
    calls: list[tools.ToolCall],
    event_handler=None,
    subtitle: str = "",
    subtitle_factory: Callable[[tools.ToolResult], str] | None = None,
) -> list[tools.ToolResult]:
    """Run the batch inside its telemetry span"""

    loop = asyncio.get_running_loop()
    agent_context = get_current_context()
    indexed: dict[int, tools.ToolResult] = {}
    combine_reads = not getattr(event_handler, "single_line_tools", False)
    merged = set()

    if combine_reads:
        merged = set(_scan_group_indices(calls=calls))

    scan_pairs: list[tuple[tools.ToolCall, tools.ToolResult]] = []

    for index, call in enumerate(calls):
        function = partial(
            _execute_single_safe,
            call=call,
            event_handler=event_handler,
            subtitle=subtitle,
            subtitle_factory=subtitle_factory,
            suppress_display=index in merged,
        )
        copied_context = contextvars.copy_context()
        cancel_scope = CancellationScope()

        if agent_context is not None:
            agent_context.tool_cancel_scope = cancel_scope

        try:
            result = await loop.run_in_executor(
                executor=None,
                func=partial(
                    _run_in_context,
                    context=copied_context,
                    cancel_scope=cancel_scope,
                    function=function,
                ),
            )
        finally:
            if (
                agent_context is not None
                and agent_context.tool_cancel_scope is cancel_scope
            ):
                agent_context.tool_cancel_scope = None

        working = None

        if agent_context is not None:
            working = agent_context.working_round

        if working is not None:
            working.invalidate()
        else:
            shell = get_shell()

            if shell is not None:
                shell.invalidate()

        await asyncio.sleep(delay=0)

        if index in merged:
            scan_pairs.append((call, result))

        indexed[index] = result

    if scan_pairs:
        show_scan_combined(pairs=scan_pairs)

    results = [indexed[index] for index in range(len(calls))]

    if agent_context is not None and agent_context._turn_stats is not None:
        for result in results:
            agent_context._turn_stats.add_tool_call(result.elapsed)

    return results
