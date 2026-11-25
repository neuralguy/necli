from __future__ import annotations

import html

try:
    from chatgpt_md_converter import telegram_format
except ModuleNotFoundError as error:
    if error.name != "chatgpt_md_converter" and not (error.name or "").startswith("chatgpt_md_converter."):
        raise
    telegram_format = None

from necli.core.models.planning import Plan, StepStatus
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization

_MAX_OUTPUT = 1500

_TG_EMOJI_OVERRIDES = {
    "poll": "📊",
    "shell": "💻",
    "read": "📖",
    "grep": "🔍",
    "patch_file": "✏️",
    "create_file": "📄",
    "web_search": "🌐",
    "web_fetch": "🌐",
    "subagent": "🤖",
    "plan": "🗺️",
    "skill": "✨",
    "docx": "📝",
    "pptx": "📽️",
    "expand_tool_result": "🔎",
}



def tool_label_with_emoji(tool_name: str, *, call: ToolCall | None) -> str:
    """Return the tool label and emoji configured for Telegram display"""
    if tool_name == "shell" and call is not None and call.args.get("background") is True:
        return "⏳ Shell"

    if tool_name.startswith("mcp__"):
        rest = tool_name[5:]

        if "__" in rest:
            server, tool_name = rest.split("__", 1)
            return f"🔌 {server}.{tool_name}"

    emoji = _TG_EMOJI_OVERRIDES.get(tool_name, "●")
    label = {"patch_file": "Patch", "create_file": "Create"}.get(
        tool_name, tool_name.replace("_", " ").title()
    )
    return f"{emoji} {label}".strip()


def line_stats(result: ToolResult) -> str:
    """Return a compact line-count summary from structured result data"""
    data = result.data
    parts = []
    changed_lines = data.get("changed_lines")

    if changed_lines is None and result.patch_changes:
        changed_lines = len(result.patch_changes)

    if changed_lines:
        parts.append(f"~{changed_lines}")

    added_lines = data.get("added_lines")

    if added_lines:
        parts.append(f"+{added_lines}")

    removed_lines = data.get("removed_lines")

    if removed_lines:
        parts.append(f"-{removed_lines}")

    if parts:
        return f" · {' '.join(parts)}"

    if data.get("line_count") is not None:
        return f" · {data['line_count']} lines"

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


def format_invocation(call: ToolCall) -> str:
    """Format a tool invocation with separately quoted Telegram arguments"""
    name = call.tool_name
    args = call.args

    if name == "shell":
        command = str(args.get("command") or "").strip()

        if command:
            return f"<pre>$ {html_escape(text=command)}</pre>"

        return f"<pre>{html_escape(text=name)}</pre>"

    lines = [f"<b>{html_escape(text=name)}</b>"]

    for key, value in args.items():
        if isinstance(value, (list, tuple)):
            value_text = ", ".join(str(item) for item in value)
        else:
            value_text = str(value)

        value_text = trunc(text=value_text.strip(), limit=200)
        lines.append(
            f"  {html_escape(text=str(key))}: <blockquote>{html_escape(text=value_text)}</blockquote>"
        )

    return "\n\n".join(lines)


def format_tool_result(
    call: ToolCall | None,
    result: ToolResult,
    *,
    settings: SettingsPort,
    localization: Localization,
) -> str:
    """Format a tool result according to the Telegram tool-output setting"""
    if result.status == "ok":
        icon = "✓"
    else:
        icon = "✗"

    label = tool_label_with_emoji(tool_name=result.name, call=call)
    elapsed = ""

    if result.elapsed:
        elapsed = f" · {localization.format_duration(seconds=result.elapsed, decimal_seconds=True)}"

    stats = ""

    if result.status == "ok":
        stats = line_stats(result=result)

    head = f"{icon} <b>{html_escape(text=label)}</b>{elapsed}{stats}"

    if result.status != "ok":
        head += f" · exit={result.exit_code}"

    if not settings.get(key="telegram_tool_io", default=True):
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
        message += f"\n{invocation}"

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
        title = step.title

        if title.startswith(icon):
            title = title[len(icon) :].lstrip()

        lines.append(
            f"{icon} <b>{index}.</b> {html_escape(text=trunc(text=title, limit=200))}"
        )

    return "\n".join(lines)


def format_status(message: str, level: str) -> str:
    """Format a status update for Telegram"""
    emoji = {"info": "ℹ️", "warning": "⚠️", "error": "❌", "success": "✅"}.get(level, "•")
    return f"{emoji} {html_escape(text=trunc(text=message, limit=500))}"


def format_user(text: str) -> str:
    """Format terminal user input for Telegram"""
    return f"👤 <b>User</b>\n{html_escape(text=trunc(text=text, limit=_MAX_OUTPUT))}"


def format_assistant(
    text: str,
    cancelled: bool,
    *,
    settings: SettingsPort,
) -> str | None:
    """Format an assistant response for Telegram"""
    body = text.strip()

    if not body and not cancelled:
        return None

    prefix = ""

    if cancelled:
        prefix = "⏹ <i>[Interrupted]</i>\n"

    if body:
        # Markdown conversion is optional; when unavailable, escape all HTML
        # instead of leaking untrusted model text into Telegram parse mode.
        rendered = telegram_format(text=body) if telegram_format is not None else html_escape(text=body)
    else:
        rendered = "[Interrupted]"

    if settings.get(key="telegram_assistant_header", default=False):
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
