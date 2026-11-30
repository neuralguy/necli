from __future__ import annotations

import html
import math

from httpx import HTTPStatusError, TimeoutException, TransportError

try:
    from chatgpt_md_converter import telegram_format
except ModuleNotFoundError as error:
    if error.name != "chatgpt_md_converter" and not (error.name or "").startswith("chatgpt_md_converter."):
        raise
    telegram_format = None

from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.planning import Plan, StepStatus
from necli.core.models.providers import ProviderCommand, ProviderView
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.formatting import format_tokens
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
    "expand_tool_result": "⤢",
}



def tool_emoji(tool_name: str, *, call: ToolCall | None) -> str:
    """Return the icon for a tool in Telegram"""
    if tool_name == "shell" and call is not None and call.args.get("background") is True:
        return "⏳"

    if tool_name.startswith("mcp__") and "__" in tool_name[5:]:
        return "🔌"

    return _TG_EMOJI_OVERRIDES.get(tool_name, "●")


def line_stats(result: ToolResult) -> str:
    """Return a compact line-count summary from structured result data"""
    data = result.data
    parts = []
    added_lines = data.get("added_lines")

    if added_lines:
        parts.append(f"+{added_lines}")

    removed_lines = data.get("removed_lines")

    if removed_lines:
        parts.append(f"-{removed_lines}")

    changed_lines = data.get("changed_lines")

    if changed_lines is None and result.patch_changes:
        changed_lines = len(result.patch_changes)

    if changed_lines:
        parts.append(f"~{changed_lines}")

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


def format_turn_failure(*, error: Exception, localization: Localization, model_request: bool) -> str:
    """Describe known provider failures without forwarding raw error data to Telegram"""
    detail = str(error).casefold()
    status = getattr(error, "status_code", None)

    if isinstance(error, HTTPStatusError):
        status = error.response.status_code

    if status is None:
        for marker in ("api error ", "http error ", "http "):
            _, found, tail = detail.partition(marker)

            if found and tail[:3].isascii() and tail[:3].isdigit():
                status = int(tail[:3])
                break

    if status == 402 or "insufficient_quota" in detail:
        key = "tgm.model_quota_exhausted"
    elif status == 429:
        key = "tgm.model_rate_limited"
    elif status in (401, 403):
        key = "tgm.model_auth_failed"
    elif status in (408, 504, 524) or isinstance(error, (TimeoutError, TimeoutException)):
        key = "tgm.model_timed_out"
    elif isinstance(status, int) and 500 <= status < 600:
        key = "tgm.model_unavailable"
    elif isinstance(error, (ConnectionError, TransportError)):
        key = "tgm.model_connection_failed"
    elif isinstance(status, int) and 400 <= status < 500:
        return localization.t(key="tgm.model_rejected", status=status)
    elif model_request:
        key = "tgm.model_failed"
    else:
        key = "tgm.turn_failed"

    return localization.t(key=key)


def task_status_header(*, text: str) -> str:
    """Format the original task excerpt for a status preview"""
    title = html_escape(text=" ".join(text[:200].split()))
    return f"📨 <i>task — {title}</i>"


def _summarize_call_args(call: ToolCall) -> str:
    """Return a compact single-line summary of a tool invocation context"""
    args = call.args

    match call.tool_name:
        case "read" | "patch_file":
            return str(args.get("path", "")).split("\n", 1)[0]
        case "shell":
            return str(args.get("command", "")).split("\n", 1)[0]
        case "grep":
            pattern = args.get("pattern")
            path = str(args.get("path", ".")).split("\n", 1)[0]

            if pattern:
                pattern = str(pattern).split("\n", 1)[0]
                return f"{pattern} ➡️ {path}"

            return path

    parts = []

    for key in ("path", "command", "pattern", "query", "name", "goal", "label"):
        value = args.get(key)

        if value in (None, "", []):
            continue

        if isinstance(value, (list, tuple)):
            value_text = f"{len(value)} items"
        else:
            value_text = str(value).split("\n", 1)[0]

        parts.append(f"{key}={value_text}")

        if len(parts) >= 2:
            break

    return ", ".join(parts)


def task_tool_entry(*, call: ToolCall | None, result: ToolResult) -> str:
    """Render one completed tool invocation for the task preview"""
    emoji = tool_emoji(tool_name=result.name, call=call)
    details = ""

    if result.name == "plan":
        details = result.output.partition("\n")[0]
    elif call is not None:
        details = _summarize_call_args(call=call)

    if result.status == "ok":
        stats = line_stats(result=result)
    else:
        stats = " ✗"

    if details:
        return f"{emoji} {trunc(text=f'{details}{stats}', limit=120)}"

    if stats:
        return f"{emoji} {trunc(text=stats.strip(), limit=120)}"

    return emoji


def _quota_countdown(*, seconds: float, localization: Localization) -> str:
    """Render time to a quota reset in localized days, hours and minutes"""
    hours, minutes = divmod(max(0, math.ceil(seconds / 60)), 60)
    days, hours = divmod(hours, 24)
    parts = []

    if days:
        parts.append(f"{days}{localization.t(key='tgm.quota_unit_d')}")

    if hours:
        parts.append(f"{hours}{localization.t(key='time.unit_h')}")

    if minutes or not parts:
        parts.append(f"{minutes}{localization.t(key='time.unit_m')}")

    return " ".join(parts)


def format_provider_status(*, providers: ProviderService, provider: ProviderView | None, model: ModelSelection, localization: Localization, show_reset_times: bool = False) -> str:
    """Render the selected model's subscription quota or configured monetary balance"""

    if provider is None:
        return ""

    if provider.descriptor.capabilities.usage_reporting:
        usage = providers.usage(provider_id=model.provider_id).values
        windows = []

        for field, reset_field, label_key in (
            ("five_hour_remaining_percent", "five_hour_reset_after_seconds", "tgm.provider_quota_5h"),
            ("remaining_percent", "reset_after_seconds", "tgm.provider_quota_week"),
        ):
            remaining = usage.get(field)

            if remaining is None:
                continue

            seconds = usage.get(reset_field)

            if show_reset_times and seconds is not None:
                windows.append(f"{_quota_countdown(seconds=seconds, localization=localization)} - {remaining:g}%")
            else:
                windows.append(f"{localization.t(key=label_key)}: {remaining:g}%")

        if show_reset_times:
            return f"📉 <b>{localization.t(key='tgm.st_quota')}:</b>\n" + ("\n".join(windows) or "—")

        return f"<b>{localization.t(key='tgm.provider_quota')}:</b> " + (" · ".join(windows) or "—")

    if provider.descriptor.capabilities.composite:
        balance = providers.execute(command=ProviderCommand(provider_id=model.model_id, action="router_balance"))
    else:
        balance = providers.usage(provider_id=model.provider_id).values["balance"]

    prefix = ""

    if show_reset_times:
        prefix = "💰 "

    return f"{prefix}<b>{localization.t(key='tgm.provider_balance')}:</b> {balance:g}$"


def format_task_status(*, header: str, requests: int, input_tokens: int, cache_tokens: int, output_tokens: int, history: list[str], localization: Localization, provider_status: str = "") -> str:
    """Format active and archived task previews with identical numbering and limits"""
    tokens = " · ".join(
        f"{icon}{format_tokens(tokens=count).replace('.0K', 'K').replace('.00M', 'M')}"
        for icon, count in (("♻️", cache_tokens), ("⬆️", input_tokens - cache_tokens), ("⬇️", output_tokens))
    )
    if provider_status:
        header = f"{header}\n{provider_status}"

    summary = f"{header}\n\n<b>Requests:</b> {requests}\n<b>Tokens:</b> {tokens}"

    if not history:
        return summary

    items = history[-20:]
    start = len(history) - len(items)
    lines = []

    if start > 0:
        if localization.get_lang() == "ru":
            lines.append(f"<i>… ещё {start}</i>")
        else:
            lines.append(f"<i>… {start} more</i>")

    for number, entry in enumerate(items, start=start + 1):
        lines.append(f"{number}. {html_escape(text=entry)}")

    return f"{summary}\n\n" + "\n".join(lines)


def format_invocation(call: ToolCall) -> str:
    """Format a tool invocation with separately quoted Telegram arguments"""
    args = call.args

    if call.is_shell:
        command = str(args.get("command") or "").strip()

        if command:
            return f"<pre>{html_escape(text=command)}</pre>"

        return ""

    lines = []

    for key, value in args.items():
        if isinstance(value, (list, tuple)):
            value_text = ", ".join(str(item) for item in value)
        else:
            value_text = str(value)

        value_text = trunc(text=" ".join(value_text.splitlines()).strip(), limit=200)
        lines.append(f"<blockquote>{html_escape(text=key)}={html_escape(text=value_text)}</blockquote>")

    return "\n".join(lines)


def format_tool_result(
    call: ToolCall | None,
    result: ToolResult,
    *,
    settings: SettingsPort,
    localization: Localization,
) -> str:
    """Format a tool result according to the Telegram tool-output setting"""
    icon = tool_emoji(tool_name=result.name, call=call)
    elapsed = ""

    if result.elapsed:
        elapsed = f" · {localization.format_duration(seconds=result.elapsed, decimal_seconds=True)}"

    if result.status == "ok":
        head = f"{icon}{elapsed}{line_stats(result=result)}"
    else:
        head = f"✗ {icon}{elapsed} · exit={result.exit_code}"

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

    if cancelled and body == "[Interrupted]":
        body = ""

    if not body and not cancelled:
        return None

    rendered = ""

    if body:
        if telegram_format is not None:
            rendered = telegram_format(text=body)
        else:
            rendered = html_escape(text=body)

    if cancelled:
        rendered = f"⏹ <i>[Interrupted]</i>\n{rendered}".rstrip()

    if settings.get(key="telegram_assistant_header", default=False):
        return f"🤖 <b>Assistant</b>\n{rendered}"

    return rendered


def format_reasoning(text: str) -> str | None:
    """Format assistant reasoning for Telegram"""
    normalized_text = text.strip()

    if not normalized_text:
        return None

    body = html_escape(text=trunc(text=normalized_text, limit=_MAX_OUTPUT))
    rendered = f"💭 <i>Thinking</i>\n<blockquote>{body}</blockquote>"

    if len(rendered) > 4096:
        body = html_escape(text=trunc(text=normalized_text, limit=800))
        rendered = f"💭 <i>Thinking</i>\n<blockquote>{body}</blockquote>"

    return rendered
