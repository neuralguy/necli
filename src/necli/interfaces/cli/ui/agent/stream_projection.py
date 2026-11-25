from __future__ import annotations

import time

from rich.console import Console, Group
from rich.text import Text

from necli.core.models.agent_events import NativeToolProgress, StreamChunkReceived, StreamLifecycleEvent
from necli.application.agent.stream_parser import _clean_display_text
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.stream_blocks import BlockStreamer
from necli.interfaces.cli.ui.agent.stream_view import render_live_group, render_partial_tool, render_reasoning_panel
from necli.interfaces.cli.ui.agent.tool_view import print_block, spinner_frames
from necli.interfaces.cli.ui.agent.shell_scope import get_shell


class StreamProjection:
    """Render and store one model response stream"""

    def __init__(self, projection) -> None:
        """Initialize stream presentation state for one CLI projection"""
        self.projection = projection
        self.console = Console()
        self.block_streamer = BlockStreamer(
            console=self.console,
            diagnostics=getattr(projection, "diagnostics", None),
            projection=projection,
        )
        self.text = ""
        self.reasoning = ""
        self.native_tools: dict[int, NativeToolProgress] = {}
        self.cancelled = False
        self.show_final = True
        self.started_at = time.monotonic()
        self.reasoning_printed = False
        self.reasoning_item = None
        self.stored_text_end = 0
        self.dynamic = False
        self._spinner_frames = spinner_frames()
        self._message_index = 1
        self.completion_preview = False

    def emit(self, event) -> None:
        """Apply one stream event to presentation state and output"""
        if isinstance(event, StreamLifecycleEvent):
            if event.kind in {"started", "preview_reset"}:
                self._start(preserve_reasoning=event.kind == "preview_reset")
                self._message_index = event.index
            elif event.kind == "native_tools":
                if self.block_streamer.has_active:
                    self.block_streamer.finalize()
                self._stop_live()
                self._flush_reasoning()
                self._store_text()
                shell = get_shell()
                if shell is not None:
                    shell.invalidate()
            elif event.kind == "completed":
                if self.completion_preview and _clean_display_text(text=self.text) == _clean_display_text(text=event.text):
                    return

                self._message_index = event.index
                self._start()
                self.text = event.text
                self._stop()
            elif event.kind == "finished":
                if not self.completion_preview:
                    self.text = event.text

                self.reasoning = event.reasoning
                self.cancelled = event.cancelled
                self.show_final = event.show_final
                self._stop()
        elif isinstance(event, StreamChunkReceived):
            if event.kind == "tool_prefix" and self.completion_preview:
                return

            if event.kind == "reasoning":
                if event.text != self.reasoning:
                    self.reasoning = event.text
                    self._store_reasoning()
                    self._render_live()
            else:
                if event.kind == "finish" and not self.completion_preview:
                    self._stop()
                    self.block_streamer.reset()
                    self.stored_text_end = 0
                    self.completion_preview = True

                self.text = event.text
                self._render()
        elif isinstance(event, NativeToolProgress):
            if event.finished:
                self.native_tools.pop(event.index, None)
            else:
                self.native_tools.pop(event.index, None)
                self.native_tools[event.index] = event

            self._render_live()

    def snapshot_history(self) -> RenderStore:
        """Snapshot static history without duplicating the active stream areas"""
        store = RenderStore()

        for item in self.projection.render_store.items:
            if item is self.reasoning_item and not self.reasoning_printed:
                continue

            store.items.append(item)

        if self.block_streamer._emitted_blocks:
            store.add_assistant_block(
                text="\n\n".join(self.block_streamer._emitted_blocks),
                message_num=self._message_index,
            )

        return store

    def _start(self, *, preserve_reasoning: bool = False) -> None:
        """Reset response rendering while retaining reasoning on preview resets"""
        self._stop_live()
        self.text = ""
        self.completion_preview = False
        self.native_tools.clear()
        self.cancelled = False
        self.show_final = True
        self.started_at = time.monotonic()

        if not preserve_reasoning:
            self.reasoning = ""
            self.reasoning_printed = False
            self.reasoning_item = None

        self.stored_text_end = 0
        self.block_streamer.reset()

    def _render(self) -> None:
        """Render visible response and reasoning progress"""
        if self.projection.context is not None and self.projection.context.silent_console:
            return
        display_text = _clean_display_text(text=self.text)

        if display_text:
            self._stop_live()
            self._flush_reasoning()
            self.block_streamer.update(full_text=display_text)
        else:
            self._render_live()

    def _render_live(self) -> None:
        """Build a dynamic reasoning and partial-tool frame"""
        if self.projection.context is not None and self.projection.context.silent_console:
            return
        shell = get_shell()
        if shell is None or self.block_streamer.has_active:
            return
        has_reasoning = not self.reasoning_printed and bool(self.reasoning.strip())
        if not has_reasoning and self._active_tool() is None:
            self._stop_live()
            return

        if not self.dynamic:
            shell.set_dynamic(key="stream", renderable=self._live_renderable)
            self.dynamic = True
        else:
            shell.invalidate()

    def _live_renderable(self):
        """Build the current dynamic reasoning and partial-tool frame"""
        with use_cli_projection(projection=self.projection):
            group = Group()

            if not self.reasoning_printed:
                group = render_live_group(
                    reasoning_text=self.reasoning,
                )

        active = self._active_tool()

        if active is not None:
            with use_cli_projection(projection=self.projection):
                partial = render_partial_tool(
                    body=active.arguments,
                    tool_name=active.name,
                    spinner_frame=self._spinner_frames[
                        int(self._elapsed() / 0.15) % len(self._spinner_frames)
                    ],
                    attrs_header="",
                )

            if partial is not None:
                if not self.reasoning_printed and self.reasoning.strip():
                    group = Group(group, Text(""), partial)
                else:
                    group = partial

        return Group(Text(""), group)

    def _flush_reasoning(self) -> None:
        """Persist and render accumulated reasoning once"""
        if self.reasoning_printed:
            return
        if not self.reasoning.strip():
            self.reasoning_printed = True
            return
        self._store_reasoning()
        if self.projection.context is None or not self.projection.context.silent_console:
            print_block(renderable=render_reasoning_panel(text=self.reasoning))
        self.reasoning_printed = True

    def _store_reasoning(self) -> None:
        """Persist the current raw reasoning replay item"""
        if not self.reasoning.strip():
            return
        if self.reasoning_item is None:
            self.reasoning_item = self.projection.render_store.add_reasoning(text=self.reasoning)
        else:
            self.projection.render_store.update_reasoning(item=self.reasoning_item, text=self.reasoning)

    def _store_text(self) -> None:
        """Persist newly rendered compact assistant response text"""
        if len(self.text) <= self.stored_text_end:
            return
        segment = self.text[self.stored_text_end:]
        if not segment.strip():
            return
        self.stored_text_end = len(self.text)
        self.projection.render_store.add_assistant_block(text=_clean_display_text(text=segment), subtitle="", message_num=self._message_index)

    def _stop(self) -> None:
        """Finalize visible blocks and replay output"""
        if not (self.projection.context is not None and self.projection.context.silent_console):
            if _clean_display_text(text=self.text):
                self._render()
                self.block_streamer.finalize()
        self._stop_live()
        self._store_text()
        self._flush_reasoning()

    def _stop_live(self) -> None:
        """Remove the stream dynamic area from the shell"""
        if not self.dynamic:
            return
        self.dynamic = False
        shell = get_shell()
        if shell is not None:
            shell.clear_dynamic(key="stream")

    def _active_tool(self) -> NativeToolProgress | None:
        """Return the most recently updated native tool with a visible preview"""
        for tool in reversed(self.native_tools.values()):
            if tool.name not in {"read", "grep", "compress_history"}:
                return tool

        return None

    def _elapsed(self) -> float:
        """Return elapsed response time in seconds"""
        return time.monotonic() - self.started_at
