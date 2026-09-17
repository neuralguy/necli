"""Renders streamed model responses and executes sealed native tool calls

Constants:
    console - Provides rendering dimensions to the compact block streamer
    _STREAM_ZONE - Names the shell dynamic zone used by the stream frame
    _NON_SPECULATIVE_TOOLS - Lists native tools deferred to the main agent loop

Classes:
    StreamEarlyAbort - Stops a response stream after a pre-execution rejection
    LiveStream - Coordinates streamed text, reasoning, native calls, and terminal output

"""

import asyncio
import json
import time
from itertools import cycle

from rich.console import Console, Group
from rich.text import Text

import tools
from agent.context import AgentContext
from agent.events import StreamChunkReceived, dispatch_event
from agent.executor import execute_and_show_async
from agent.native_tool_stream import (
    CallState,
    NativeCall,
    NativeToolStreamParser,
    merge_argument_fragment,
)
from agent.sanitizer import sanitize_response
from agent.stream_parser import _clean_display_text
from agent.streaming import ResponseAssembler, StreamingToolPipeline
from agent.working import continue_working_round
from config.logger import SLOW_API_TTFB_THRESHOLD, info, logger, warning
from tools.runtime.tool_calls import native_tool_calls_to_calls
from ui.agent.stream_blocks import BlockStreamer
from ui.agent.stream_view import (
    render_live_group,
    render_partial_tool,
    render_reasoning_panel,
)
from ui.agent.tool_view import _store_assistant, print_block, spinner_frames
from ui.shell import get_shell

console = Console()

_STREAM_ZONE = "stream"

_NON_SPECULATIVE_TOOLS = frozenset({"plan", "poll", "subagent"})


class StreamEarlyAbort(Exception):
    """Stops a response stream after a pre-execution rejection"""


class LiveStream:
    """Streaming with provider-native tool-call execution"""

    def __init__(self, model: str, ctx: AgentContext, message_num: int = 1):
        """Initialize stream state for one model response"""
        self.model = model
        self.ctx = ctx
        self.message_num = message_num
        self._assembler = ResponseAssembler()
        self._tool_pipeline = StreamingToolPipeline()
        self._reasoning_printed = False
        self._reasoning_store_item = None
        self._reasoning_started_at: float | None = None
        self.start_time = time.monotonic()
        self._first_chunk_time: float | None = None
        self._ttfb: float | None = None
        self.inline_results: list[tools.ToolResult] = []
        self.inline_call_keys: list[tuple[str, str]] = []
        self._dyn = False
        self._current_text_start = 0
        self._printed_text_end = 0
        self._tcycle = cycle(spinner_frames())
        self._wcycle = cycle(spinner_frames())
        self._last_block_end_time = time.monotonic()
        self._spin_last_tick = 0.0
        self._spin_tframe = next(self._tcycle)
        self._spin_wframe = next(self._wcycle)
        self._block_streamer = BlockStreamer(console=console)
        self._stored_text_end: int = 0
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

    def _ts(self):
        """Returns the current thinking spinner frame"""
        self._tick_spinners()
        return self._spin_tframe

    def _ws(self):
        """Returns the current tool spinner frame"""
        self._tick_spinners()
        return self._spin_wframe

    def _tick_spinners(self):
        """Advances spinner frames at the configured visual cadence"""
        now = time.monotonic()
        if now - self._spin_last_tick >= 0.1:
            self._spin_tframe = next(self._tcycle)
            self._spin_wframe = next(self._wcycle)
            self._spin_last_tick = now

    def _clean(self, text: str) -> str:
        """Removes tool syntax from text intended for terminal display"""
        return _clean_display_text(text)

    def _get_current_text(self) -> str:
        """Returns unprinted response text"""
        start = max(self._current_text_start, self._printed_text_end)
        return self._clean(self.buffer[start:])

    def _get_partial_tool_info(self):
        """Returns the active native tool data for live rendering"""
        if self._native_tool_chunks:
            active = self._active_native_tool_chunk()
            if active is not None:
                return True, active["args"], active["name"] or "tool", ""
        return False, "", "shell", ""

    def _elapsed_since(self, started_at: float | None) -> float | None:
        """Returns elapsed seconds from an optional monotonic timestamp"""
        if started_at is None:
            return None

        return time.monotonic() - started_at

    def _render_live(self):
        """Builds the current dynamic stream frame"""
        hp, pb, pt, pa = self._get_partial_tool_info()
        if self._reasoning_printed:
            live_reasoning = ""
        else:
            live_reasoning = self.reasoning_buffer

        group = render_live_group(
            reasoning_text=live_reasoning,
            reasoning_elapsed=self._elapsed_since(self._reasoning_started_at),
        )
        if hp:
            partial = render_partial_tool(
                body=pb,
                tool_name=pt,
                spinner_frame=self._ws(),
                attrs_header=pa,
            )
            if partial is not None:
                group = Group(group, partial)
        return Group(Text(""), group)

    def _start_live(self):
        """Shows a dynamic frame when reasoning or a native tool is active"""
        if getattr(self.ctx, "silent_console", False):
            return
        sh = get_shell()
        if sh is None or self._block_streamer.has_active:
            return
        has_reasoning = not self._reasoning_printed and bool((self.reasoning_buffer or "").strip())
        has_thought = False
        has_partial = self._get_partial_tool_info()[0]
        if not has_reasoning and not has_thought and not has_partial:
            return
        sh.set_dynamic(key=_STREAM_ZONE, renderable=self._render_live)
        self._dyn = True

    def _stop_live(self):
        """Removes the dynamic stream frame from the shell"""
        if not self._dyn:
            return
        self._dyn = False
        sh = get_shell()
        if sh is not None:
            sh.clear_dynamic(key=_STREAM_ZONE)

    def _update_live(self):
        """Requests an immediate dynamic stream-frame redraw"""
        if not self._dyn:
            return
        sh = get_shell()
        if sh is not None:
            sh.invalidate()

    def _flush_reasoning_static(self):
        """Prints accumulated reasoning outside the dynamic stream frame"""
        if self._reasoning_printed:
            return
        rb = self.reasoning_buffer or ""
        if not rb.strip():
            self._reasoning_printed = True
            return
        self._store_reasoning_raw()
        if getattr(self.ctx, "silent_console", False):
            self._reasoning_printed = True
            return
        print_block(
            render_reasoning_panel(rb, elapsed=self._elapsed_since(self._reasoning_started_at))
        )
        self._reasoning_printed = True

    def _store_reasoning_raw(self) -> None:
        """Stores raw reasoning for replay"""
        raw = self.reasoning_buffer or ""
        if not raw.strip():
            return
        store = getattr(self.ctx, "render_store", None)
        if store is None:
            return

        item = self._reasoning_store_item
        if item is None:
            self._reasoning_store_item = store.add_reasoning(raw)
        else:
            store.update_reasoning(item, raw)

    def start(self):
        """Resets state and begins terminal tracking for a model response"""
        self.start_time = time.monotonic()
        self._first_chunk_time = None
        self.buffer = ""
        self.reasoning_buffer = ""
        self._reasoning_printed = False
        self._reasoning_store_item = None
        self._reasoning_started_at = None
        self.inline_results = []
        self.inline_call_keys = []
        self._deferred_native_scan_calls = []
        self.ctx.step_tracker.reset()
        self._current_text_start = 0
        self._printed_text_end = 0
        self._tcycle = cycle(spinner_frames())
        self._wcycle = cycle(spinner_frames())
        self._last_block_end_time = time.monotonic()
        self._block_streamer.reset()
        self._stored_text_end = 0
        self._native_tool_chunks = {}
        self._native_parser = NativeToolStreamParser()
        self._pending_exec_tasks = []
        self._native_scheduled_indexes = set()
        self._native_executed_indexes = set()
        self._native_exec_lock = None
        self._native_tools_started = False
        self._ttfb = None
        continue_working_round(ctx=self.ctx, model=self.model, message_num=self.message_num)
        self._start_live()

    def on_reasoning_update(self, text: str):
        """Updates terminal and event consumers with accumulated reasoning"""
        if text == self.reasoning_buffer:
            return
        if self._reasoning_started_at is None and text.strip():
            self._reasoning_started_at = time.monotonic()
        self.reasoning_buffer = text
        self._store_reasoning_raw()
        current = getattr(self.ctx, "working_round", None)
        if current is not None:
            current.update_stream(text)
        dispatch_event(
            sink=getattr(self.ctx, "event_handler", None),
            event=StreamChunkReceived(text=text, kind="reasoning"),
        )
        if not self._dyn:
            self._start_live()
        else:
            self._update_live()

    def _freeze_reasoning_before_native_tools(self) -> None:
        """Prints reasoning before the first native tool result"""
        if self._native_tools_started:
            return
        self._native_tools_started = True

        self._stop_live()
        if not self._reasoning_printed and self.reasoning_buffer.strip():
            self._flush_reasoning_static()

        sh = get_shell()
        if sh is not None:
            sh.invalidate()

    def _active_native_tool_chunk(self) -> dict | None:
        """Returns the earliest unfinished executable native tool chunk"""
        for index in sorted(self._native_tool_chunks):
            if index in self._native_executed_indexes:
                continue
            chunk = self._native_tool_chunks[index]
            if str(chunk.get("name") or "") in {"read", "grep"}:
                continue
            return chunk
        return None

    def _refresh_after_native_tool(self, index: int) -> None:
        """Clears completed tool state and refreshes terminal indicators"""
        self._native_executed_indexes.add(index)
        self._native_tool_chunks.pop(index, None)

        current = getattr(self.ctx, "working_round", None)
        if current is not None:
            active = self._active_native_tool_chunk()
            if active is not None:
                current.update_stream(
                    active.get("args", ""),
                    current_call=str(active.get("name") or "tool"),
                )
            else:
                current.invalidate()

        sh = get_shell()
        if sh is not None:
            sh.invalidate()

    def _schedule_native_call(self, call: NativeCall, *, final: bool = False) -> None:
        """Schedules an executable sealed native call"""

        if call.name in _NON_SPECULATIVE_TOOLS:
            return
        if call.index in self._native_scheduled_indexes:
            return
        if call.parsed_args() is None:
            return

        task = self._tool_pipeline.schedule(
            coroutine=self._exec_sealed_call(call),
            index=call.index,
            name=call.name,
            final=final,
        )
        if task is None:
            logger.debug("native stream exec: no running loop or duplicate")

    def on_native_tool_update(self, chunks: list[dict]) -> None:
        """Accumulates native call deltas and schedules newly sealed calls"""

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

        if self._native_tool_chunks:
            current = getattr(self.ctx, "working_round", None)
            active = self._active_native_tool_chunk()
            if current is not None and active is not None:
                current.update_stream(
                    active.get("args", ""),
                    current_call=str(active.get("name") or "tool"),
                )
            self._block_streamer.finalize()
            if not self._dyn:
                self._start_live()
            else:
                self._update_live()
            sh = get_shell()
            if sh is not None:
                sh.invalidate()

        ready = self._native_parser.feed(chunks)
        for call in ready:
            self._schedule_native_call(call)

    async def _execute_native_calls(self, pending: list[tuple[NativeCall, tools.ToolCall]]) -> None:
        """Executes native calls in one batch and records their results"""
        from agent.loop import _tool_call_identity

        if not pending:
            return
        native_calls, tool_calls = zip(*pending, strict=True)
        call_keys = [_tool_call_identity(tool_call) for tool_call in tool_calls]
        results = await execute_and_show_async(
            calls=list(tool_calls),
            event_handler=self.ctx.event_handler,
        )
        self.inline_results.extend(results)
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
        await self._execute_native_calls(pending)

    async def _flush_deferred_native_scan_tools(self) -> None:
        """Executes deferred read and grep calls in one batch"""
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
            self._stop_live()
            await asyncio.sleep(delay=0)

            if tool_call.tool_name in ("read", "grep"):
                self._deferred_native_scan_calls.append((call, tool_call))
            else:
                await self._flush_deferred_native_scan_tools_locked()
                await self._execute_native_calls([(call, tool_call)])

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

    def cancel_pending_executions(self) -> None:
        """Cancels pending native tool executions"""
        self._tool_pipeline.cancel()

    async def on_text_update(self, text: str):
        """Updates terminal and event consumers with accumulated response text"""
        self._init_first_chunk()
        self.buffer = text
        self._update_working_round(text)
        self._emit_stream_chunk(text)

        self._compact_feed_blocks()

    async def on_text_complete(self, text: str) -> None:
        """Reconciles the streamed buffer with the provider's final response"""
        if text != self.buffer:
            await self.on_text_update(text)

    def _init_first_chunk(self) -> None:
        """Records time to first response chunk for metrics"""
        if self._first_chunk_time is None:
            self._first_chunk_time = time.monotonic() - self.start_time
            self._ttfb = self._first_chunk_time

            info("api.stream.first", ttfb=self._ttfb)

            if self._ttfb > SLOW_API_TTFB_THRESHOLD:
                warning("api.stream.first.slow", ttfb=self._ttfb)

    def _update_working_round(self, text: str) -> None:
        """Updates the active working round with response progress"""
        current = getattr(self.ctx, "working_round", None)
        if current is not None:
            has_partial, _body, partial_name, _attrs = self._get_partial_tool_info()
            current_call = ""
            if has_partial:
                current_call = partial_name

            current.update_stream(text, current_call=current_call)

    def _emit_stream_chunk(self, text: str) -> None:
        """Sends raw streamed text to the configured event handler"""
        dispatch_event(
            sink=getattr(self.ctx, "event_handler", None),
            event=StreamChunkReceived(text=text, kind="text"),
        )

    def _store_compact_segment(self) -> None:
        """Stores the current compact response segment for replay"""
        start = max(self._stored_text_end, self._current_text_start)
        end = len(self.buffer)
        if end <= start:
            return
        cleaned = self._clean(self.buffer[start:end])
        if not cleaned or not cleaned.strip():
            return
        self._stored_text_end = end
        _store_assistant(cleaned, subtitle="", message_num=self.message_num)

    def _compact_feed_blocks(self) -> None:
        """Feeds visible response text to the compact block streamer"""
        if getattr(self.ctx, "silent_console", False):
            return
        start = self._current_text_start
        end = len(self.buffer)
        if end <= start:
            return
        raw = self.buffer[start:end]
        cleaned = self._clean(raw)
        if not cleaned:
            return
        self._stop_live()
        if not self._block_streamer.has_active and not self._block_streamer._emitted_any:
            self._flush_reasoning_static()
        self._block_streamer.update(cleaned)

    def stop(self, show_final: bool = True, cancelled: bool = False):
        """Finalizes terminal output and sanitizes the completed response"""
        self._compact_feed_blocks()
        self._stop_live()
        self._block_streamer.finalize()
        self._store_compact_segment()

        remaining = self._get_current_text()
        if not self._reasoning_printed and self.reasoning_buffer.strip():
            self._flush_reasoning_static()
        if show_final and remaining.strip():
            self._printed_text_end = len(self.buffer)

        self.buffer = sanitize_response(self.buffer)
