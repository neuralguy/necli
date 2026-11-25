import asyncio
import json
import time
from dataclasses import replace

from necli.core.models.tools import ToolCall, ToolResult
from necli.application.agent.context import AgentContext
from necli.core.models.agent_events import NativeToolProgress, RoundProgressEvent, StreamChunkReceived, StreamLifecycleEvent
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.native_tool_stream import CallState, NativeCall, NativeToolStreamParser, merge_argument_fragment
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.streaming import ResponseAssembler, StreamingToolPipeline
from necli.application.tools.tool_calls import native_tool_calls_to_calls, tool_call_identity


class StreamEarlyAbort(Exception):
    """Stops a response stream after a pre-execution rejection"""


class LiveStream:
    """Streaming with provider-native tool-call execution"""

    def __init__(self, model: str, ctx: AgentContext, message_num: int = 1, defer_execution: bool = False):
        """Initialize stream state for one model response"""
        self.model = model
        self.ctx = ctx
        self.message_num = message_num
        self.defer_execution = defer_execution
        self._assembler = ResponseAssembler()
        self._tool_pipeline = StreamingToolPipeline()
        self._reasoning_started_at: float | None = None
        self.start_time = time.monotonic()
        self._first_chunk_time: float | None = None
        self._ttfb: float | None = None
        self.inline_results: list[ToolResult] = []
        self.inline_calls: list[ToolCall] = []
        self.inline_call_keys: list[tuple[str, str]] = []
        self._native_tool_chunks: dict[int, dict] = {}
        self._native_tools_started: bool = False

    @property
    def buffer(self) -> str:
        """Returns the accumulated response text"""
        return self._assembler.text

    @buffer.setter
    def buffer(self, value: str) -> None:
        """Stores the accumulated response text"""
        self._assembler.text = value

    @property
    def reasoning_buffer(self) -> str:
        """Returns the accumulated reasoning text"""
        return self._assembler.reasoning

    @reasoning_buffer.setter
    def reasoning_buffer(self, value: str) -> None:
        """Stores the accumulated reasoning text"""
        self._assembler.reasoning = value

    @property
    def _native_parser(self):
        """Returns the native-call parser owned by the response assembler"""
        return self._assembler.native_parser

    @_native_parser.setter
    def _native_parser(self, value) -> None:
        """Replaces the native-call parser owned by the response assembler"""
        self._assembler.native_parser = value

    @property
    def _pending_exec_tasks(self):
        """Returns speculative native-call tasks owned by the tool pipeline"""
        return self._tool_pipeline.pending_tasks

    @_pending_exec_tasks.setter
    def _pending_exec_tasks(self, value) -> None:
        """Replaces speculative native-call tasks owned by the tool pipeline"""
        self._tool_pipeline.pending_tasks = value

    @property
    def _deferred_native_scan_calls(self):
        """Returns deferred read and grep calls owned by the tool pipeline"""
        return self._tool_pipeline.deferred_native_calls

    @_deferred_native_scan_calls.setter
    def _deferred_native_scan_calls(self, value) -> None:
        """Replaces deferred read and grep calls owned by the tool pipeline"""
        self._tool_pipeline.deferred_native_calls = value

    @property
    def _native_scheduled_indexes(self):
        """Returns indexes scheduled by the native-call tool pipeline"""
        return self._tool_pipeline.scheduled_indexes

    @_native_scheduled_indexes.setter
    def _native_scheduled_indexes(self, value) -> None:
        """Replaces indexes scheduled by the native-call tool pipeline"""
        self._tool_pipeline.scheduled_indexes = value

    @property
    def _native_executed_indexes(self):
        """Returns indexes executed by the native-call tool pipeline"""
        return self._tool_pipeline.executed_indexes

    @_native_executed_indexes.setter
    def _native_executed_indexes(self, value) -> None:
        """Replaces indexes executed by the native-call tool pipeline"""
        self._tool_pipeline.executed_indexes = value

    @property
    def _native_exec_lock(self):
        """Returns the native-call execution lock owned by the tool pipeline"""
        return self._tool_pipeline.execution_lock

    @_native_exec_lock.setter
    def _native_exec_lock(self, value) -> None:
        """Replaces the native-call execution lock owned by the tool pipeline"""
        self._tool_pipeline.execution_lock = value

    def start(self):
        """Resets state and begins terminal tracking for a model response"""
        self.start_time = time.monotonic()
        self._first_chunk_time = None
        self.buffer = ""
        self.reasoning_buffer = ""
        self._reasoning_started_at = None
        self.inline_results = []
        self.inline_calls = []
        self.inline_call_keys = []
        self._deferred_native_scan_calls = []
        self.ctx.step_tracker.reset()
        self._native_tool_chunks = {}
        self._native_parser = NativeToolStreamParser(diagnostics=self.ctx.diagnostics)
        self._pending_exec_tasks = []
        self._native_scheduled_indexes = set()
        self._native_executed_indexes = set()
        self._native_exec_lock = None
        self._native_tools_started = False
        self._ttfb = None
        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="continue", model=self.model, index=self.message_num))
        self.ctx.event_handler.emit(event=StreamLifecycleEvent(kind="started", model=self.model, index=self.message_num))

    def on_reasoning_update(self, text: str):
        """Updates terminal and event consumers with accumulated reasoning"""
        if text == self.reasoning_buffer:
            return
        if self._reasoning_started_at is None and text.strip():
            self._reasoning_started_at = time.monotonic()
        self.reasoning_buffer = text
        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="stream", text=text, index=self.message_num))
        self.ctx.event_handler.emit(event=StreamChunkReceived(text=text, kind="reasoning"))

    def _freeze_reasoning_before_native_tools(self) -> None:
        """Prints reasoning before the first native tool result"""
        if self._native_tools_started:
            return
        self._native_tools_started = True
        self.ctx.event_handler.emit(event=StreamLifecycleEvent(kind="native_tools", model=self.model, index=self.message_num, reasoning=self.reasoning_buffer))

    def _active_native_tool_chunk(self) -> dict | None:
        """Returns the earliest unfinished executable native tool chunk"""
        for index in sorted(self._native_tool_chunks):
            if index in self._native_executed_indexes:
                continue
            chunk = self._native_tool_chunks[index]
            descriptor = self.ctx.tool_catalog.get(name=str(chunk.get("name") or ""))

            if descriptor is not None and descriptor.policy.stream_phase == "after_stream":
                continue
            return chunk
        return None

    def _refresh_after_native_tool(self, index: int) -> None:
        """Clears completed tool state and refreshes terminal indicators"""
        self._native_executed_indexes.add(index)
        self._native_tool_chunks.pop(index, None)

        self.ctx.event_handler.emit(event=NativeToolProgress(index=index, name="", arguments="", finished=True))

    def _schedule_native_call(self, call: NativeCall, *, final: bool = False) -> None:
        """Schedules an executable sealed native call"""

        if self.defer_execution:
            return

        descriptor = self.ctx.tool_catalog.get(name=call.name)

        if descriptor is not None and descriptor.policy.stream_phase == "after_stream":
            return
        if call.index in self._native_scheduled_indexes:
            return
        if call.parsed_args() is None:
            return

        task = self._tool_pipeline.schedule(
            coroutine=self._exec_sealed_call(call=call),
            index=call.index,
            name=call.name,
            final=final,
        )
        if task is None:
            self.ctx.diagnostics.record(level="DEBUG", event_name="stream.schedule.skipped", message="Native stream execution was not scheduled", values={})

    def on_native_tool_update(self, chunks: list[dict]) -> None:
        """Accumulates native call deltas and schedules newly sealed calls"""

        if any(chunk.get("reset") for chunk in chunks):
            self._native_parser = NativeToolStreamParser(diagnostics=self.ctx.diagnostics)
            self._native_tool_chunks.clear()
            self.ctx.event_handler.emit(event=StreamLifecycleEvent(kind="started", model=self.model, index=self.message_num))

        saw_real_tool = False

        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            index = chunk.get("index", 0)
            if not isinstance(index, int):
                index = 0
            if index in self._native_executed_indexes:
                continue

            current = self._native_tool_chunks.setdefault(
                index,
                {
                    "name": "",
                    "args": "",
                },
            )
            name = chunk.get("name")
            if name and not current["name"]:
                current["name"] = str(name)
            args = chunk.get("args")
            if isinstance(args, str) and args:
                current["args"] = merge_argument_fragment(current["args"], args)
            elif isinstance(args, dict):
                current["args"] = merge_argument_fragment(
                    current["args"],
                    json.dumps(args, ensure_ascii=False),
                )

            current_name = str(current.get("name") or "")
            if current_name:
                saw_real_tool = True

        if saw_real_tool:
            self._freeze_reasoning_before_native_tools()

        for index, current in self._native_tool_chunks.items():
            descriptor = self.ctx.tool_catalog.get(name=str(current["name"]))

            if descriptor is not None and descriptor.category == "control":
                continue

            self.ctx.event_handler.emit(event=NativeToolProgress(index=index, name=str(current["name"]), arguments=current["args"]))
            self.ctx.event_handler.emit(event=RoundProgressEvent(kind="stream", index=index + 1, call=str(current["name"]), detail=current["args"]))

        ready = self._native_parser.feed(chunks)

        for call in self._native_parser.calls:
            if call.name == "finish":
                text = call.preview_text()

                if text:
                    self._init_first_chunk()
                    self.ctx.event_handler.emit(event=StreamChunkReceived(text=text, kind="finish"))

                break

        for call in ready:
            self._schedule_native_call(call)

    async def _execute_native_calls(self, pending: list[tuple[NativeCall, ToolCall]]) -> None:
        """Executes native calls in one batch and records their results"""
        if not pending:
            return
        native_calls, tool_calls = zip(*pending, strict=True)
        call_keys = [tool_call_identity(call=tool_call) for tool_call in tool_calls]
        results = await execute_and_show_async(
            calls=[replace(tool_call, args=dict(tool_call.args)) for tool_call in tool_calls],
            event_handler=self.ctx.event_handler,
            context=self.ctx,
        )
        self.inline_results.extend(results)
        self.inline_calls.extend(tool_calls)
        self.inline_call_keys.extend(call_keys)
        for native_call in native_calls:
            native_call.state = CallState.EXECUTED
        if any(result.fatal for result in results):
            self.ctx.interrupted = True

    async def _flush_deferred_native_scan_tools_locked(self) -> None:
        """Executes deferred read and grep calls while holding the execution lock"""
        if not self._deferred_native_scan_calls:
            return
        pending = list(self._deferred_native_scan_calls)
        self._deferred_native_scan_calls.clear()
        await self._execute_native_calls(pending=pending)

    async def _flush_deferred_native_scan_tools(self) -> None:
        """Execute deferred parallel-safe calls in one batch"""
        if not self._deferred_native_scan_calls:
            return
        if self._native_exec_lock is None:
            self._native_exec_lock = asyncio.Lock()
        async with self._native_exec_lock:
            await self._flush_deferred_native_scan_tools_locked()

    async def _exec_sealed_call(self, call: NativeCall) -> None:
        """Executes one sealed native call while the response is streaming"""

        args = call.parsed_args()
        if args is None:
            return

        tool_calls = native_tool_calls_to_calls(
            native_calls=[{"name": call.name, "args": args, "id": call.id}]
        )
        if not tool_calls:
            return

        tool_call = tool_calls[0]
        if self._native_exec_lock is None:
            self._native_exec_lock = asyncio.Lock()

        async with self._native_exec_lock:
            self._freeze_reasoning_before_native_tools()
            await asyncio.sleep(delay=0)

            descriptor = self.ctx.tool_catalog.get(name=tool_call.tool_name)

            if descriptor is not None and descriptor.policy.scheduling == "parallel_safe":
                self._deferred_native_scan_calls.append((call, tool_call))
            else:
                await self._flush_deferred_native_scan_tools_locked()
                await self._execute_native_calls(pending=[(call, tool_call)])

        self._refresh_after_native_tool(call.index)

    async def drain_pending_executions(self) -> None:
        """Seals remaining calls and waits for started native executions"""
        remaining = self._native_parser.finish()
        for call in remaining:
            self._schedule_native_call(call, final=True)

        if self._pending_exec_tasks:
            await asyncio.gather(*self._pending_exec_tasks)
            await self._flush_deferred_native_scan_tools()
            self._pending_exec_tasks.clear()

    async def cancel_and_drain_pending_executions(self) -> None:
        """Cancel and join speculative executions before returning to the turn owner"""
        tasks = list(self._pending_exec_tasks)
        self.cancel_pending_executions()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def cancel_pending_executions(self) -> None:
        """Cancels pending native tool executions"""
        self._tool_pipeline.cancel()

    async def on_text_update(self, text: str):
        """Updates terminal and event consumers with accumulated response text"""
        self._init_first_chunk()
        self.buffer = text
        self._update_working_round(text)
        self._emit_stream_chunk(text)

    async def on_text_complete(self, text: str) -> None:
        """Reconciles the streamed buffer with the provider's final response"""
        if text != self.buffer:
            await self.on_text_update(text)

    def _init_first_chunk(self) -> None:
        """Records time to first response chunk for metrics"""
        if self._first_chunk_time is None:
            self._first_chunk_time = time.monotonic() - self.start_time
            self._ttfb = self._first_chunk_time

            self.ctx.diagnostics.record(level="INFO", event_name="api.stream.first", message="First response chunk", values={"ttfb": self._ttfb})

    def _update_working_round(self, text: str) -> None:
        """Updates the active round with streamed response text"""
        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="stream", text=text, index=self.message_num))

    def _emit_stream_chunk(self, text: str) -> None:
        """Sends accumulated response text to event consumers"""
        self.ctx.event_handler.emit(event=StreamChunkReceived(text=text, kind="text"))

    def stop(self, show_final: bool = True, cancelled: bool = False):
        """Finalizes terminal output and sanitizes the completed response"""
        self.ctx.event_handler.emit(event=StreamLifecycleEvent(kind="finished", model=self.model, index=self.message_num, text=self.buffer, reasoning=self.reasoning_buffer, show_final=show_final, cancelled=cancelled))
        self.buffer = sanitize_response(self.buffer)
