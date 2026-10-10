import json
import uuid
from collections.abc import Mapping
from typing import Any

from necli.core.json_parser import loads_lenient
from necli.core.models.agent import TokenUsage
from necli.core.models.messages import ModelMessage
from necli.core.models.tools import ToolCall


def content_to_text(*, content: Any) -> str:
    """Extract text from neutral string or multimodal message content"""
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []

        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])

        return "".join(parts)

    if content is None:
        return ""

    return str(content)


def map_model_message(*, result: Mapping[str, Any]) -> ModelMessage:
    """Convert a native response while retaining exact tool identities and arguments"""
    tool_calls = []

    for call in result.get("tool_calls") or ():
        args = call.get("args", call.get("arguments", {}))

        if isinstance(args, str):
            args = loads_lenient(args)

        command = args.get("command")

        if not isinstance(command, str):
            command = json.dumps(obj=args, ensure_ascii=False)

        tool_calls.append(
            ToolCall(
                command=command,
                tool_name=call["name"],
                args=args,
                id=call.get("id") or f"call_{uuid.uuid4().hex[:16]}",
            )
        )

    return ModelMessage(
        role="assistant", content=result.get("text") or "", tool_calls=tuple(tool_calls)
    )


def map_token_usage(*, value: Mapping[str, Any]) -> TokenUsage:
    """Convert native adapter counts and provider token counts into canonical usage"""
    return TokenUsage(
        input_tokens=value.get("input")
        or value.get("input_tokens")
        or value.get("prompt_tokens")
        or 0,
        output_tokens=value.get("output")
        or value.get("output_tokens")
        or value.get("completion_tokens")
        or 0,
        cache_read_tokens=value.get("cache_read")
        or value.get("cache_read_input_tokens")
        or value.get("cache_read_tokens")
        or 0,
    )
