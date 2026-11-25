from __future__ import annotations

import json

from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.tokens import TokenCounter
from necli.application.sessions.session import Session
from necli.interfaces.shared.time import format_local
from necli.application.sessions.transcript import deserialize_tool_result, message_tool_calls, parse_tool_results, pair_tool_results
from necli.interfaces.cli.ui.formatting import format_tokens


def _fence(text: str, language: str = "") -> str:
    """Wrap text in a Markdown fenced block safe against nested fences"""
    marker = "```"

    while marker in text:
        marker += "`"

    return f"{marker}{language}\n{text}\n{marker}"


def _assistant_meta(message: Message) -> str:
    """Build the parenthesized assistant header metadata"""
    parts: list[str] = []

    if message.model:
        parts.append(message.model)

    if message.duration:
        parts.append(format_duration(seconds=message.duration))

    if isinstance(message.usage, dict):
        usage = message.usage
    else:
        usage = {}

    input_tokens = int(usage.get("input") or 0)
    output_tokens = int(usage.get("output") or 0) or message.tokens
    cache_tokens = int(usage.get("cache_read") or 0)
    token_parts: list[str] = []

    if input_tokens:

        if cache_tokens:
            token_parts.append(
                f"↑c{format_tokens(n=cache_tokens)}/{format_tokens(n=input_tokens)}"
            )
        else:
            token_parts.append(f"↑{format_tokens(n=input_tokens)}")

    if output_tokens:
        token_parts.append(f"↓{format_tokens(n=output_tokens)}")

    if token_parts:
        parts.append(" ".join(token_parts))

    if not parts:
        return ""

    return f" ({' · '.join(parts)})"


def _tool_block(
    call: ToolCall,
    result: ToolResult,
    token_counter: TokenCounter,
    model: str,
) -> str:
    """Build one Markdown tool block from a paired call and result"""
    input_json = json.dumps(call.args, ensure_ascii=False, indent=2, default=str)
    input_tokens = format_tokens(n=token_counter.count(text=input_json, model=model))
    output_tokens = format_tokens(n=token_counter.count(text=result.output, model=model))
    header = f"**Tool: {call.tool_name or result.name} · ↑{input_tokens} ↓{output_tokens}**"

    return "\n\n".join(
        (
            header,
            "**Input:**",
            _fence(text=input_json, language="json"),
            "**Output:**",
            _fence(text=result.output),
        )
    )


def build_export_markdown(session: Session) -> str:
    """Build the complete Markdown transcript of one session"""
    sub_input = int(getattr(session, "subagent_input_tokens", 0) or 0)
    sub_output = int(getattr(session, "subagent_output_tokens", 0) or 0)
    sub_cache = int(getattr(session, "subagent_cache_read_tokens", 0) or 0)
    tokens_line = " · ".join(
        (
            f"↑{format_tokens(n=session.input_tokens + sub_input)} in",
            f"↓{format_tokens(n=session.output_tokens + sub_output)} out",
            f"~{format_tokens(n=session.cache_read_tokens + sub_cache)} cache",
            f"{format_tokens(n=session.total_tokens + sub_input + sub_output)} total",
        )
    )
    header = "\n".join(
        (
            f"# {session.title or session.id}",
            "",
            f"**Session ID:** {session.id}",
            f"**Created:** {format_local(ts=session.created_at)}",
            f"**Updated:** {format_local(ts=session.updated_at)}",
            "",
            f"**Tokens:** {tokens_line}",
        )
    )
    blocks: list[str] = []
    pending_calls: list[ToolCall] = []

    for message in session.messages:
        if message.role == "user":

            if message.content.startswith("[BACKGROUND WORK FINISHED]"):
                continue

            blocks.append(f"## User\n\n{message.content}")
            continue

        if message.role == "assistant":
            meta = _assistant_meta(message=message)
            blocks.append(f"## Assistant{meta}\n\n{message.content}")
            continue

        if message.role == "tool_call":
            pending_calls.extend(message_tool_calls(message=message))
            continue

        if message.role != "tool_result":
            continue

        if message.tool_results:
            results = [
                deserialize_tool_result(d=result) for result in message.tool_results
            ]
        else:
            results = parse_tool_results(text=message.content)

        for call, result in pair_tool_results(pending_calls=pending_calls, results=results):
            blocks.append(
                _tool_block(
                    call=call,
                    result=result,
                    token_counter=session.token_counter,
                    model=session.last_model,
                )
            )

    if not blocks:
        return header + "\n"

    return "\n\n---\n\n".join([header, *blocks]) + "\n"
