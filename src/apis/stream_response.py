"""Rebuild one final provider response from streaming API events.

Streaming transports emit dozens or thousands of delta events.  ``api_raw`` is
meant for inspecting the response the model produced, not the transport chatter,
so these helpers collapse provider-specific streams into the same shape as a
normal non-streaming response as closely as possible.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from copy import deepcopy
from typing import Any


def _append_text(current: Any, piece: Any) -> str:
    return (current if isinstance(current, str) else "") + (
        piece if isinstance(piece, str) else ""
    )


def finalize_openai_chat_stream(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Collapse OpenAI-compatible ``chat.completion.chunk`` events."""
    top: dict[str, Any] = {}
    choices: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] | None = None

    for event in events:
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("error"), (dict, str)):
            return {"error": deepcopy(event.get("error"))}

        for key, value in event.items():
            if key not in {"choices", "usage", "error"} and value is not None:
                top[key] = deepcopy(value)

        if isinstance(event.get("usage"), dict):
            usage = deepcopy(event["usage"])

        for raw_choice in event.get("choices") or []:
            if not isinstance(raw_choice, dict):
                continue
            index = int(raw_choice.get("index", 0) or 0)
            state = choices.setdefault(
                index,
                {
                    "index": index,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": None,
                    "_tools": {},
                },
            )
            message = state["message"]
            delta = raw_choice.get("delta") or {}
            if isinstance(delta, dict):
                role = delta.get("role")
                if role:
                    message["role"] = role

                content = delta.get("content")
                if isinstance(content, str):
                    message["content"] = _append_text(message.get("content"), content)
                elif content not in (None, []):
                    # Some compatible APIs may stream structured content parts.
                    existing = message.get("content")
                    if not isinstance(existing, list):
                        existing = [] if not existing else [{"type": "text", "text": str(existing)}]
                    if isinstance(content, list):
                        existing.extend(deepcopy(content))
                    else:
                        existing.append(deepcopy(content))
                    message["content"] = existing

                for reasoning_key in ("reasoning_content", "reasoning"):
                    piece = delta.get(reasoning_key)
                    if isinstance(piece, str) and piece:
                        message[reasoning_key] = _append_text(
                            message.get(reasoning_key), piece
                        )

                refusal = delta.get("refusal")
                if isinstance(refusal, str) and refusal:
                    message["refusal"] = _append_text(message.get("refusal"), refusal)

                raw_tool_calls = delta.get("tool_calls") or []
                for raw_tool in raw_tool_calls:
                    if not isinstance(raw_tool, dict):
                        continue
                    tool_index = int(raw_tool.get("index", 0) or 0)
                    tool = state["_tools"].setdefault(
                        tool_index,
                        {
                            "index": tool_index,
                            "id": None,
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        },
                    )
                    if raw_tool.get("id"):
                        tool["id"] = raw_tool["id"]
                    if raw_tool.get("type"):
                        tool["type"] = raw_tool["type"]
                    function = raw_tool.get("function") or {}
                    if isinstance(function, dict):
                        if function.get("name"):
                            tool["function"]["name"] = _append_text(
                                tool["function"].get("name"), function["name"]
                            )
                        arguments = function.get("arguments")
                        if isinstance(arguments, str):
                            tool["function"]["arguments"] = _append_text(
                                tool["function"].get("arguments"), arguments
                            )

                # Preserve provider-specific delta fields without clobbering
                # the fields that need concatenation above.
                for key, value in delta.items():
                    if key not in {
                        "role",
                        "content",
                        "reasoning_content",
                        "reasoning",
                        "refusal",
                        "tool_calls",
                    } and value is not None:
                        message[key] = deepcopy(value)

            finish_reason = raw_choice.get("finish_reason")
            if finish_reason is not None:
                state["finish_reason"] = finish_reason

            for key, value in raw_choice.items():
                if key not in {"index", "delta", "finish_reason"} and value is not None:
                    state[key] = deepcopy(value)

    final_choices: list[dict[str, Any]] = []
    for index in sorted(choices):
        state = choices[index]
        tools = state.pop("_tools")
        message = state["message"]
        if tools:
            final_tools = []
            for tool_index in sorted(tools):
                tool = tools[tool_index]
                # ``index`` exists only in streaming deltas, not in the final
                # Chat Completions message schema.
                tool.pop("index", None)
                if tool.get("id") is None:
                    tool.pop("id", None)
                final_tools.append(tool)
            message["tool_calls"] = final_tools
        final_choices.append(state)

    # Convert the transport object name to the ordinary final-response name.
    if top.get("object") == "chat.completion.chunk":
        top["object"] = "chat.completion"
    top["choices"] = final_choices
    if usage is not None:
        top["usage"] = usage
    return top


def finalize_anthropic_stream(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Collapse Anthropic Messages SSE events into one final message object."""
    message: dict[str, Any] = {
        "type": "message",
        "role": "assistant",
        "content": [],
    }
    blocks: dict[int, dict[str, Any]] = {}
    json_inputs: dict[int, str] = {}
    usage: dict[str, Any] = {}

    for event in events:
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        if etype == "error":
            return {"type": "error", "error": deepcopy(event.get("error"))}

        if etype == "message_start":
            started = event.get("message") or {}
            if isinstance(started, dict):
                message.update(deepcopy(started))
                message["content"] = []
                if isinstance(started.get("usage"), dict):
                    usage.update(deepcopy(started["usage"]))
            continue

        if etype == "content_block_start":
            index = int(event.get("index", 0) or 0)
            block = event.get("content_block") or {}
            if isinstance(block, dict):
                blocks[index] = deepcopy(block)
                if block.get("type") == "tool_use":
                    initial_input = block.get("input")
                    if isinstance(initial_input, str):
                        json_inputs[index] = initial_input
                    else:
                        json_inputs[index] = ""
            continue

        if etype == "content_block_delta":
            index = int(event.get("index", 0) or 0)
            delta = event.get("delta") or {}
            if not isinstance(delta, dict):
                continue
            block = blocks.setdefault(index, {})
            dtype = delta.get("type")
            if dtype == "text_delta":
                block["type"] = block.get("type") or "text"
                block["text"] = _append_text(block.get("text"), delta.get("text"))
            elif dtype == "thinking_delta":
                block["type"] = block.get("type") or "thinking"
                block["thinking"] = _append_text(
                    block.get("thinking"), delta.get("thinking")
                )
            elif dtype == "signature_delta":
                block["signature"] = _append_text(
                    block.get("signature"), delta.get("signature")
                )
            elif dtype == "input_json_delta":
                json_inputs[index] = _append_text(
                    json_inputs.get(index), delta.get("partial_json")
                )
            else:
                for key, value in delta.items():
                    if key != "type" and value is not None:
                        block[key] = deepcopy(value)
            continue

        if etype == "message_delta":
            delta = event.get("delta") or {}
            if isinstance(delta, dict):
                for key, value in delta.items():
                    if value is not None:
                        message[key] = deepcopy(value)
            event_usage = event.get("usage") or {}
            if isinstance(event_usage, dict):
                usage.update(deepcopy(event_usage))

    for index, raw_input in json_inputs.items():
        block = blocks.setdefault(index, {"type": "tool_use"})
        if raw_input:
            try:
                block["input"] = json.loads(raw_input)
            except json.JSONDecodeError:
                block["input"] = raw_input
        elif "input" not in block:
            block["input"] = {}

    if blocks:
        message["content"] = [blocks[index] for index in sorted(blocks)]
    if usage:
        message["usage"] = usage
    return message


__all__ = [
    "finalize_anthropic_stream",
    "finalize_openai_chat_stream",
]
