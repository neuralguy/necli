from __future__ import annotations

import json

from necli.application.sessions.session import Session
from necli.application.sessions.transcript import (
    deserialize_tool_result,
    message_tool_calls,
    pair_tool_results,
    parse_tool_results,
)
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.tokens import TokenCounter
from necli.interfaces.shared.formatting import format_cost, format_tokens
from necli.interfaces.shared.localization import DEFAULT_LANGUAGE, format_duration, t
from necli.interfaces.shared.time import format_local


def _fence(text: str, language: str = "") -> str:
    """Wrap text in a Markdown fenced block safe against nested fences"""
    marker = "```"

    while marker in text:
        marker += "`"

    return f"{marker}{language}\n{text}\n{marker}"


def _assistant_meta(message: Message, *, language: str = DEFAULT_LANGUAGE) -> str:
    """Build the parenthesized assistant header metadata"""
    parts: list[str] = []

    if message.model:
        parts.append(message.model)

    if message.duration:
        parts.append(format_duration(seconds=message.duration, language=language))

    if isinstance(message.usage, dict):
        usage = message.usage
    else:
        usage = {}

    input_tokens = int(usage.get("input") or 0)
    output_tokens = int(usage.get("output") or 0) or message.tokens
    cache_tokens = int(usage.get("cache_read") or 0)
    token_parts: list[str] = []

    if cache_tokens:
        token_parts.append(f"♻{format_tokens(tokens=cache_tokens)}")

    if input_tokens:
        token_parts.append(f"↑{format_tokens(tokens=input_tokens - cache_tokens)}")

    if output_tokens:
        token_parts.append(f"↓{format_tokens(tokens=output_tokens)}")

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
    input_tokens = format_tokens(tokens=token_counter.count(text=input_json, model=model))
    output_tokens = format_tokens(tokens=token_counter.count(text=result.output, model=model))
    header = f"**Tool: {call.tool_name or result.name} · ↑{input_tokens} ↓{output_tokens}**"

    return "\n\n".join(
        (
            header,
            "**Input:**",
            _fence(text=input_json, language="json"),
            "**Output:**",
            _fence(text=result.output or "(no output)"),
        )
    )


def _worked_block(content: str, *, language: str) -> str:
    """Build a completed working-round summary from its saved metadata"""
    summary = json.loads(content)
    outcome = summary.get("outcome", "worked")
    label = t(key=f"status.{outcome}", language=language)
    model = summary.get("model", "")
    model_label = ""

    if model:
        model_label = f" ({model})"

    elapsed = format_duration(seconds=summary.get("elapsed", 0), language=language)
    lines = [f"**{label}{model_label} {elapsed}**"]

    for prefix, title in (("", "Main"), ("subagent_", "Subagents")):
        requests = summary.get(f"{prefix}ai_requests", 0)
        calls = summary.get(f"{prefix}calls", 0)
        cache = summary.get(f"{prefix}cache_read_tokens", 0)
        input_tokens = summary.get(f"{prefix}input_tokens", 0)
        output_tokens = summary.get(f"{prefix}output_tokens", 0)

        if prefix and not any((requests, calls, cache, input_tokens, output_tokens)):
            continue

        estimated = ""

        if not prefix and summary.get("output_estimated"):
            estimated = "~"

        lines.append(
            f"{title}: {requests} requests · {calls} calls · ♻{format_tokens(tokens=cache)} "
            f"↑{format_tokens(tokens=input_tokens - cache)} ↓{estimated}{format_tokens(tokens=output_tokens)}"
        )

    return "  \n".join(lines)


def build_export_markdown(session: Session, *, language: str = DEFAULT_LANGUAGE) -> str:
    """Build the complete Markdown transcript of one session"""
    sub_input = int(getattr(session, "subagent_input_tokens", 0) or 0)
    sub_output = int(getattr(session, "subagent_output_tokens", 0) or 0)
    sub_cache = int(getattr(session, "subagent_cache_read_tokens", 0) or 0)
    tokens_line = " · ".join(
        (
            f"↑{format_tokens(tokens=session.input_tokens + sub_input - session.cache_read_tokens - sub_cache)} in",
            f"↓{format_tokens(tokens=session.output_tokens + sub_output)} out",
            f"♻{format_tokens(tokens=session.cache_read_tokens + sub_cache)} cache",
            f"{format_tokens(tokens=session.total_tokens + sub_input + sub_output)} total",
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
            f"**Tokens:** {tokens_line}  ",
            f"**Total cost:** ≈{format_cost(cost=session.total_cost)}",
        )
    )
    blocks: list[tuple[float, int, str]] = []
    pending_calls: list[ToolCall] = []

    for message_index, message in enumerate(session.messages):
        if message.role == "user":

            if getattr(message, "synthetic", False) or message.content.startswith("[BACKGROUND WORK FINISHED]"):
                continue

            blocks.append((message.timestamp, message_index, f"## User\n\n{message.content}"))
            continue

        if message.role == "assistant":
            meta = _assistant_meta(message=message, language=language)
            blocks.append((message.timestamp, message_index, f"## Assistant{meta}\n\n{message.content}"))
            continue

        if message.role == "worked":
            blocks.append((message.timestamp, message_index, _worked_block(content=message.content, language=language)))
            continue

        if message.role == "tool_call":
            pending_calls.extend(message_tool_calls(message=message))
            continue

        if message.role not in {"tool_result", "background_result"}:
            continue

        if message.tool_results:
            results = [
                deserialize_tool_result(d=result) for result in message.tool_results
            ]
        else:
            results = parse_tool_results(text=message.content)

        if message.role == "background_result":
            calls = message_tool_calls(message=message)
        else:
            calls = pending_calls

        for call, result in pair_tool_results(pending_calls=calls, results=results):
            blocks.append(
                (message.timestamp, message_index, _tool_block(
                    call=call,
                    result=result,
                    token_counter=session.token_counter,
                    model=session.last_model,
                ))
            )

    running_blocks: list[tuple[float, int, str]] = []

    for worker in session.subagent_activity:
        meta = _assistant_meta(
            message=Message(
                role="assistant", content="", model=worker["model"],
                usage={"input": worker["input_tokens"], "output": worker["output_tokens"], "cache_read": worker.get("cache_read_tokens", 0)},
            ),
            language=language,
        )

        for activity in worker["calls"]:
            call = ToolCall(command="", tool_name=activity["name"], args=activity["args"], id=activity["id"])
            started = format_local(ts=activity["started_at"])
            heading = f"## Subagent {worker['index'] + 1}{meta}\n\n---\n\n**Started:** {started}"

            if activity["finished_at"] is None:
                input_json = json.dumps(call.args, ensure_ascii=False, indent=2, default=str)
                input_tokens = format_tokens(tokens=session.token_counter.count(text=input_json, model=worker["model"]))
                block = "\n\n".join((
                    heading,
                    f"**Tool: {call.tool_name} · ↑{input_tokens} · running**",
                    "**Input:**",
                    _fence(text=input_json, language="json"),
                ))
                running_blocks.append((activity["started_at"], len(running_blocks), block))
            else:
                result = deserialize_tool_result(d=activity["result"])
                tool_block = _tool_block(
                    call=call, result=result, token_counter=session.token_counter,
                    model=worker["model"],
                )

                finished = format_local(ts=activity["finished_at"])
                blocks.append((activity["finished_at"], activity["completion_order"], f"{heading}\n\n**Finished:** {finished}\n\n{tool_block}"))

    blocks.sort(key=lambda block: block[:2])
    running_blocks.sort(key=lambda block: block[0])

    if not blocks and not running_blocks:
        return header + "\n"

    return "\n\n---\n\n".join([header, *(block for _, _, block in blocks + running_blocks)]) + "\n"
