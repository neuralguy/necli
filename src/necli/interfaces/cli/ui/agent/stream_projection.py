from __future__ import annotations

import time

from rich.console import Console, Group
from rich.text import Text

from necli.application.agent.stream_parser import _clean_display_text
from necli.application.workspace_context import get_working_dir
from necli.core.models.agent_events import (
    NativeToolProgress,
    StreamChunkReceived,
    StreamLifecycleEvent,
)
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.agent.stream_blocks import BlockStreamer
from necli.interfaces.cli.ui.agent.stream_view import (
    PreparedToolPreview,
    ToolArgumentPreview,
    extract_tool_argument,
    prepare_tool_preview,
    render_live_group,
    render_reasoning_panel,
)
from necli.interfaces.cli.ui.agent.tool_view import print_block
from necli.interfaces.cli.ui.configuration.i18n import get_lang
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.terminal import term_size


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
        self._reasoning_cache: tuple[tuple, Group] | None = None
        self._tool_cache: tuple[tuple, PreparedToolPreview] | None = None
        self._argument_preview = ToolArgumentPreview()
        self._argument_event: NativeToolProgress | None = None
        self._argument: tuple[str, str] | None = None
        self._message_index = 1
        self.completion_preview = False

    def emit(self, event) -> None:
        """Apply one stream event to presentation state and output"""
        if isinstance(event, StreamLifecycleEvent):
            if event.kind in {"started", "restarted", "preview_reset"}:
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

                if self._argument_event is not None and self._argument_event.index == event.index:
                    self._clear_tool_preview()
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
        self._clear_tool_preview()
        self._reasoning_cache = None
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
        shell = get_shell()

        if shell is None:
            width, _ = term_size()
        else:
            width = shell._width()

        settings = current_ui_settings()
        appearance = getattr(settings, "appearance_revision", None)
        layout = None

        if callable(appearance):
            revision = appearance()

            if revision is not None:
                layout = (id(settings), revision, width, self.projection.expanded_preview, get_lang())

        reasoning = None
        active = self._active_tool()

        with use_cli_projection(projection=self.projection):
            if not self.reasoning_printed and self.reasoning.strip():
                reasoning = self._prepare_reasoning(layout=layout, width=width)

            if active is not None:
                partial = self._prepare_tool(active=active, layout=layout).render(elapsed=self._elapsed())

                if reasoning is not None:
                    return Group(Text(""), Group(reasoning, Text(""), partial))

                return Group(Text(""), partial)

        if reasoning is not None:
            return Group(Text(""), reasoning)

        return Group(Text(""))

    def _prepare_reasoning(self, layout: tuple | None, width: int) -> Group:
        """Reuse one prepared reasoning renderable for the current content and layout"""
        key = (layout, self.reasoning, self.projection.latex_converter)

        if layout is not None and self._reasoning_cache is not None and self._reasoning_cache[0] == key:
            return self._reasoning_cache[1]

        group = render_live_group(reasoning_text=self.reasoning, terminal_width=width)
        self._reasoning_cache = None

        if layout is not None:
            self._reasoning_cache = key, group

        return group

    def _clear_tool_preview(self) -> None:
        """Release decoded arguments and formatted content for the previous call"""
        self._argument_preview = ToolArgumentPreview()
        self._argument_event = None
        self._argument = None
        self._tool_cache = None

    def _prepare_tool(self, active: NativeToolProgress, layout: tuple | None) -> PreparedToolPreview:
        """Reuse decoded arguments across animation ticks and restyle on layout changes"""
        previous = self._argument_event

        if previous != active:
            if previous is not None and (previous.index != active.index or previous.name != active.name):
                self._clear_tool_preview()

            self._argument_preview.update(body=active.arguments)
            self._argument = extract_tool_argument(tool_name=active.name, preview=self._argument_preview)
            self._argument_event = active
            self._tool_cache = None

        key = (layout, get_working_dir())

        if layout is not None and self._tool_cache is not None and self._tool_cache[0] == key:
            return self._tool_cache[1]

        preview = prepare_tool_preview(body=active.arguments, tool_name=active.name, primary=self._argument, workdir=key[1])
        self._tool_cache = None

        if layout is not None:
            self._tool_cache = key, preview

        return preview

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
        self._reasoning_cache = None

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
