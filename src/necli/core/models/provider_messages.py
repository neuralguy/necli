from __future__ import annotations

import json
from typing import Any

from necli.core.json_parser import loads_lenient


class BaseMessage:
    """Stores provider message content and metadata"""

    role: str = ""

    def __init__(self, content: Any = "", **kwargs: Any) -> None:
        """Initialize message content and metadata"""
        self.content = content
        self.additional_kwargs: dict = kwargs.pop("additional_kwargs", None) or {}
        self.response_metadata: dict = kwargs.pop("response_metadata", None) or {}

    def __repr__(self) -> str:
        """Return a concise message representation"""
        content = "<complex>"

        if isinstance(self.content, str):
            content = self.content

        if len(content) > 80:
            content = content[:80] + "..."

        return f"{type(self).__name__}({content!r})"


class SystemMessage(BaseMessage):
    """Represents a system instruction"""

    role = "system"


class HumanMessage(BaseMessage):
    """Represents a user message"""

    role = "user"


class ToolMessage(BaseMessage):
    """Represents a tool result and call identity"""

    role = "tool"

    def __init__(
        self, content: Any = "", tool_call_id: str = "", name: str = "", **kwargs: Any
    ) -> None:
        """Initialize a tool result and its associated call identity"""
        super().__init__(content, **kwargs)
        self.tool_call_id = tool_call_id
        self.name = name or "tool"


class AIMessage(BaseMessage):
    """Represents an assistant message and optional tool calls"""

    role = "assistant"

    def __init__(
        self,
        content: Any = "",
        tool_calls: list | None = None,
        usage_metadata: dict | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize assistant content, tool calls, and usage"""
        super().__init__(content, **kwargs)
        self.tool_calls: list = list(tool_calls or [])
        self.usage_metadata: dict = usage_metadata or {}


class AIMessageChunk(AIMessage):
    """Accumulates streamed assistant fragments"""

    def __init__(
        self,
        content: Any = "",
        tool_calls: list | None = None,
        tool_call_chunks: list | None = None,
        usage_metadata: dict | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize an assistant chunk and its partial tool calls"""
        super().__init__(content, tool_calls=tool_calls, usage_metadata=usage_metadata, **kwargs)
        self.tool_call_chunks: list = list(tool_call_chunks or [])

    def __add__(self, other: AIMessageChunk) -> AIMessageChunk:
        """Merge another streamed assistant fragment"""
        if not isinstance(other, AIMessageChunk):
            return NotImplemented

        first_content = ""
        second_content = ""

        if isinstance(self.content, str):
            first_content = self.content

        if isinstance(other.content, str):
            second_content = other.content
        merged_kwargs = dict(self.additional_kwargs)

        for key, value in (other.additional_kwargs or {}).items():
            if key == "reasoning_content":
                merged_kwargs[key] = (merged_kwargs.get(key) or "") + (value or "")
            else:
                merged_kwargs[key] = value

        merged_metadata = dict(self.response_metadata)
        merged_metadata.update(other.response_metadata or {})
        merged_usage = other.usage_metadata or self.usage_metadata or {}
        merged_chunks = _merge_tool_call_chunks(self.tool_call_chunks, other.tool_call_chunks)
        merged_calls = _tc_chunks_to_tool_calls(merged_chunks)

        if not merged_calls:
            merged_calls = list(other.tool_calls or self.tool_calls or [])

        return AIMessageChunk(
            content=first_content + second_content,
            tool_calls=merged_calls,
            tool_call_chunks=merged_chunks,
            usage_metadata=merged_usage,
            additional_kwargs=merged_kwargs,
            response_metadata=merged_metadata,
        )


def _merge_tool_call_chunks(a: list, b: list) -> list:
    """Merge tool-call fragments by index while preserving IDs and argument text"""
    by_index: dict[int, dict] = {}
    order: list[int] = []

    for source in (a, b):
        for chunk in source or []:
            index = chunk.get("index", 0)

            if index not in by_index:
                by_index[index] = {"index": index, "id": None, "name": None, "args": ""}
                order.append(index)

            slot = by_index[index]

            if chunk.get("id") and not slot.get("id"):
                slot["id"] = chunk["id"]

            if chunk.get("name") and not slot.get("name"):
                slot["name"] = chunk["name"]

            args_piece = chunk.get("args") or ""

            if isinstance(args_piece, str) and args_piece:
                slot["args"] += args_piece

    return [by_index[index] for index in order]


def _tc_chunks_to_tool_calls(chunks: list) -> list:
    """Convert accumulated tool-call fragments into parsed tool calls"""
    result = []

    for chunk in chunks or []:
        args_raw = chunk.get("args") or ""

        if isinstance(args_raw, str):
            try:
                if not args_raw.strip():
                    args = {}
                else:
                    args = loads_lenient(args_raw)

            except json.JSONDecodeError as error:
                args = {"_invalid_json": True, "_raw_args": args_raw, "_parse_error": str(error)}
        elif isinstance(args_raw, dict):
            args = args_raw
        else:
            args = {}

        result.append(
            {
                "id": chunk.get("id") or "",
                "name": chunk.get("name") or "",
                "args": args,
                "type": "tool_call",
            }
        )

    return result
