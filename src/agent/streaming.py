"""Streaming response state objects.

Classes:
    ResponseAssembler - Stores the response text, reasoning, and native tool parser used by LiveStream
        __init__ - Initializes empty response buffers and a native tool parser
    StreamingToolPipeline - Stores speculative native tool execution state used by LiveStream
        schedule - Starts a speculative native tool task and records its index
        cancel - Cancels every speculative native tool task still in progress
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass, field

from agent.native_tool_stream import NativeCall, NativeToolStreamParser
from tools.runtime.models import ToolCall


class ResponseAssembler:
    """Stores the response buffers and native tool parser used by LiveStream"""

    def __init__(self) -> None:
        """Initializes empty response buffers and a native tool parser"""
        self.text = ""
        self.reasoning = ""
        self.native_parser = NativeToolStreamParser()


@dataclass(slots=True)
class StreamingToolPipeline:
    """Stores speculative native tool execution state used by LiveStream"""

    pending_tasks: list[asyncio.Task[object]] = field(default_factory=list)
    deferred_native_calls: list[tuple[NativeCall, ToolCall]] = field(default_factory=list)
    scheduled_indexes: set[int] = field(default_factory=set)
    executed_indexes: set[int] = field(default_factory=set)
    execution_lock: asyncio.Lock | None = None

    def schedule(
        self,
        coroutine: Coroutine[object, object, object],
        *,
        index: int,
        name: str,
        final: bool = False,
    ) -> asyncio.Task[object] | None:
        """Starts a speculative native tool task and records its index"""
        if index in self.scheduled_indexes:
            coroutine.close()
            return None

        self.scheduled_indexes.add(index)

        prefix = "spec"
        if final:
            prefix = "spec-final"

        task = asyncio.create_task(coro=coroutine, name=f"{prefix}-{index}-{name}")
        self.pending_tasks.append(task)
        return task

    def cancel(self) -> None:
        """Cancels every speculative native tool task still in progress"""
        for task in self.pending_tasks:
            if not task.done():
                task.cancel()

        self.pending_tasks.clear()
