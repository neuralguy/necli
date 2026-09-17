"""Format agent events for Telegram without performing bridge I/O

Constants:
    _MAX_OUTPUT: Limits characters mirrored from a user or assistant message


Functions:
    tool_label_with_emoji: Returns the configured display label for a tool
    line_stats: Returns a compact line-count summary for a file operation
    trunc: Limits text length while preserving its beginning and end
    html_escape: Escapes text for Telegram HTML
    format_invocation: Formats a tool invocation for a Telegram code block
    format_tool_result: Formats a tool result for Telegram
    format_plan: Formats a plan for Telegram
    format_status: Formats a status update for Telegram
    format_user: Formats terminal user input for Telegram
    format_assistant: Formats an assistant response for Telegram
    format_reasoning: Formats assistant reasoning for Telegram
"""

from __future__ import annotations

import html
import re

from chatgpt_md_converter import telegram_format

import config
import tools
from agent.planner import Plan, StepStatus
from config.i18n import format_duration
from config.ui import ui

_MAX_OUTPUT = 1500


def tool_label_with_emoji(tool_name: str) -> str:
    """Return the tool label and emoji configured for Telegram display"""
    if tool_name.startswith("mcp__"):
        rest = tool_name[5:]

        if "__" in rest:
            server, tool_name = rest.split("__", 1)
            info = ui.mcp_display(server, tool_name)
            emoji = (info.get("emoji") or "🔌").strip()
            label = info.get("label") or f"{server}.{tool_name}"
            return f"{emoji} {label}".strip()

    entry = ui.tool(name=tool_name)
    emoji = (entry.get("emoji") or "").strip()
    label = entry.get("label") or tool_name
    return f"{emoji} {label}".strip()


def line_stats(result: tools.ToolResult) -> str:
    """Return a compact line-count summary for a file operation"""
    output = result.output

    if result.name == "patch_file":
        # Match a changed-line count followed by the word changed in a patch summary
        changed = re.search(pattern=r"(\d+)\s+changed", string=output)
        # Match a plus-prefixed added-line count followed by the word added in a patch summary
        added = re.search(pattern=r"\+(\d+)\s+added", string=output)
        # Match a minus-prefixed removed-line count followed by the word removed in a patch summary
        removed = re.search(pattern=r"-(\d+)\s+removed", string=output)
        parts = []

        if changed:
            parts.append(f"~{changed.group(1)}")

        if added:
            parts.append(f"+{added.group(1)}")

        if removed:
            parts.append(f"-{removed.group(1)}")

        if parts:
            return f" · {' '.join(parts)}"

        return ""

    if result.name == "create_file":
        # Match a line count followed by the word lines in a file creation summary
        match = re.search(pattern=r"(\d+)\s+lines", string=output)

        if match:
            return f" · {match.group(1)} lines"

        return ""

    return ""


def trunc(text: str, limit: int) -> str:
    """Limit text length while preserving its beginning and end"""
    if not text:
        return ""

    if len(text) <= limit:
        return text

    head = limit // 2
    tail_length = max(0, limit - head - 20)  # Remaining output length in characters
    return (
        f"{text[:head]}\n…(truncated {len(text) - limit} chars)…\n{text[len(text) - tail_length :]}"
    )


def html_escape(text: str) -> str:
    """Escape text for Telegram HTML while preserving quote characters"""
    return html.escape(s=text, quote=False)


def format_invocation(call: tools.ToolCall) -> str:
    """Format a tool invocation for a Telegram code block"""
    name = call.tool_name
    args = call.args

    if name == "shell":
        command = str(args.get("command") or "").strip()

        if command:
            return f"$ {command}"

        return name

    lines = [name]

    for key, value in args.items():
        if isinstance(value, (list, tuple)):
            value_text = ", ".join(str(item) for item in value)
        else:
            value_text = str(value)

        value_text = value_text.strip()

        if "\n" in value_text:
            lines.append(f"{key}:")
            lines.append(value_text)
        else:
            lines.append(f"  {key}: {trunc(text=value_text, limit=200)}")

    return "\n".join(lines)


def format_tool_result(
    call: tools.ToolCall | None,
    result: tools.ToolResult,
) -> str:
    """Format a tool result according to the Telegram tool-output setting"""
    if result.status == "ok":
        icon = "✓"
    else:
        icon = "✗"

    label = tool_label_with_emoji(tool_name=result.name)
    elapsed = ""

    if result.elapsed:
        elapsed = f" · {format_duration(seconds=result.elapsed, decimal_seconds=True)}"

    stats = ""

    if result.status == "ok":
        stats = line_stats(result=result)

    head = f"{icon} <b>{html_escape(text=label)}</b>{elapsed}{stats}"

    if result.status != "ok":
        head += f" · exit={result.exit_code}"

    if not config.get_telegram_tool_io():
        if result.status == "ok":
            return head

        error = result.output.strip()

        if error:
            first = error.split("\n", 1)[0].strip()
            return f"{head}\n<i>{html_escape(text=trunc(text=first, limit=200))}</i>"

        return head

    message = head
    invocation = ""

    if call:
        invocation = format_invocation(call=call)

    if invocation:
        message += f"\n<pre>{html_escape(text=trunc(text=invocation, limit=600))}</pre>"

    output = result.output.strip()

    if output:
        message += f"\n<pre>{html_escape(text=trunc(text=output, limit=1200))}</pre>"

    return message


def format_plan(plan: Plan) -> str:
    """Format a plan for Telegram"""
    icons = {
        StepStatus.PENDING: "⏳",
        StepStatus.IN_PROGRESS: "▶️",
        StepStatus.DONE: "✅",
        StepStatus.SKIPPED: "⏭",
    }
    lines = [f"📋 <b>Plan</b> [{plan.progress_str}]"]

    if plan.goal:
        lines.append(f"<i>{html_escape(text=trunc(text=plan.goal, limit=200))}</i>")

    for index, step in enumerate(plan.steps, start=1):
        icon = icons.get(step.status, "•")
        lines.append(
            f"{icon} <b>{index}.</b> {html_escape(text=trunc(text=step.title, limit=200))}"
        )

    return "\n".join(lines)


def format_status(message: str, level: str) -> str:
    """Format a status update for Telegram"""
    emoji = {"info": "ℹ️", "warning": "⚠️", "error": "❌", "success": "✅"}.get(level, "•")
    return f"{emoji} {html_escape(text=trunc(text=message, limit=500))}"


def format_user(text: str) -> str:
    """Format terminal user input for Telegram"""
    return f"👤 <b>User</b>\n{html_escape(text=trunc(text=text, limit=_MAX_OUTPUT))}"


def format_assistant(text: str, cancelled: bool) -> str | None:
    """Format an assistant response for Telegram"""
    body = text.strip()

    if not body and not cancelled:
        return None

    prefix = ""

    if cancelled:
        prefix = "⏹ <i>[Interrupted]</i>\n"

    if body:
        rendered = telegram_format(text=trunc(text=body, limit=_MAX_OUTPUT))
    else:
        rendered = "[Interrupted]"

    if config.get_telegram_assistant_header():
        return f"🤖 <b>Assistant</b>\n{prefix}{rendered}"

    return f"{prefix}{rendered}"


def format_reasoning(text: str) -> str | None:
    """Format assistant reasoning for Telegram"""
    normalized_text = text.strip()

    if not normalized_text:
        return None

    return (
        f"💭 <i>Thinking</i>\n<blockquote>"
        f"{html_escape(text=trunc(text=normalized_text, limit=_MAX_OUTPUT))}"
        f"</blockquote>"
    )
