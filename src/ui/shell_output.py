"""Render dynamic shell output, static scrollback, queue rows, and status state

Constants:
    _STATIC_QUEUE_MAX - Limits pending static output callbacks before old entries are dropped
    ROW_WINDOW_SIZE - Limits the number of compact row groups visible at once

Classes:
    ShellOutputMixin - Adds output and compact-row behavior to the interactive shell
        set_dynamic - Sets or removes one dynamic renderable
        clear_dynamic - Removes one dynamic renderable
        _resolve - Resolves a dynamic callable or returns its value
        _frame_id - Returns the current prompt-toolkit render counter
        _animating - Reports whether visible dynamic content needs periodic redraws
        _dynamic_ansi - Renders all dynamic zones into one ANSI block
        _emit_static - Queues a static write above the live application frame
        _schedule_static_flush - Schedules one terminal-safe static queue flush
        _drain_static - Executes all pending static output callbacks
        print_static - Prints a Rich renderable permanently into scrollback
        print_block - Prints a top-level Rich block with consistent vertical spacing
        print_block_raw - Prints a top-level ANSI block with consistent vertical spacing
        static_tail_blank - Reports whether scrollback currently ends with a blank row
        ensure_static_blank - Ensures scrollback ends with one semantic blank row
        print_static_raw - Prints pre-rendered ANSI text permanently into scrollback
        set_status - Updates the framed status text
        set_queued_messages - Replaces the editable queued-message snapshot
        _queued_capacity - Returns the queued-message card capacity for the current terminal
        _visible_queued_messages - Returns visible queued messages and summary rows
        _queued_fragments - Builds prompt-toolkit fragments for queued messages
        _queued_height - Returns the visible queued-message card height
        _mascot_answer_render - Renders and caches the mascot answer below input
        _mascot_answer_fragments - Builds prompt-toolkit fragments for the mascot answer
        _mascot_answer_height - Returns the rendered mascot answer row count
        _queue_edit_hint - Returns the queued-message edit hint when applicable
        set_goal - Sets or clears the persistent interactive goal row
        attach_rows - Attaches one compact row group
        detach_rows - Detaches one compact row group and repairs focus state
        _all_rows - Returns attached activity row groups in display order
        _focus_rows - Returns activity rows followed by the persistent goal row
        _visible_row_entries - Returns visible row groups with absolute indices
        _visible_rows - Returns currently visible row groups
        _hidden_row_summary - Summarizes row groups outside the visible window

Functions:
    _render_mascot_markdown - Renders mascot markdown into prompt-toolkit fragments
"""

from __future__ import annotations

import asyncio
import io
import sys
from collections.abc import Callable
from typing import Any

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app_or_none
from rich.console import Console, Group
from rich.text import Text

from config.i18n import t as tr
from config.logger import logger
from ui.agent.markdown import ResponseMarkdown
from ui.rendering import _raw_ends_blank, _renderable_ends_blank
from ui.rows import RowGroup
from ui.text_layout import clip_visible

_STATIC_QUEUE_MAX = 500
ROW_WINDOW_SIZE = 4


def _render_mascot_markdown(text: str, width: int) -> list[list[tuple[str, str]]]:
    """Render mascot markdown into prompt-toolkit fragments"""
    if text.count("```") % 2:
        text += "\n```"

    console = Console(
        file=io.StringIO(),
        width=width,
        no_color=True,
        highlight=False,
        emoji=False,
        legacy_windows=False,
    )
    segments = console.render(
        ResponseMarkdown(text), console.options.update_width(width)
    )

    lines: list[list[tuple[str, str]]] = [[]]

    for seg in segments:
        if seg.control:
            continue

        attrs: list[str] = []

        if seg.style:
            rs = console.get_style(seg.style)

            if rs is not None:
                if rs.bold:
                    attrs.append("bold")
                elif rs.italic:
                    attrs.append("italic")
                elif rs.underline:
                    attrs.append("underline")

        style = " ".join(["class:mascot.answer", *attrs])
        chunks = seg.text.split("\n")

        if chunks[0]:
            lines[-1].append((style, chunks[0]))

        for chunk in chunks[1:]:
            lines.append([])

            if chunk:
                lines[-1].append((style, chunk))

    for line in lines:
        while line and not line[-1][1].strip():
            line.pop()

        if line:
            style, text = line[-1]
            line[-1] = (style, text.rstrip())

    while lines and not lines[-1]:
        lines.pop()

    return lines


class ShellOutputMixin:
    """Add output and compact-row behavior to the interactive shell"""

    def set_dynamic(self, key: str, renderable: Any) -> None:
        """Set or remove one dynamic renderable"""
        if renderable is None:
            self.clear_dynamic(key=key)
            return

        if key not in self._dynamic:
            self._dynamic_order.append(key)

        self._dynamic[key] = renderable
        self._dynamic_version += 1

        if self.overlay is None:
            self.invalidate()

    def clear_dynamic(self, key: str) -> None:
        """Remove one dynamic renderable"""
        if key in self._dynamic:
            del self._dynamic[key]
            self._dynamic_order = [k for k in self._dynamic_order if k != key]
            self._dynamic_version += 1

            if self.overlay is None:
                self.invalidate()

    def _resolve(self, value: Any) -> Any:
        """Resolve a dynamic callable or return its value"""
        if callable(value):
            return value()

        return value

    def _frame_id(self) -> int:
        """Return the current prompt-toolkit render counter"""
        app = self.app

        if app is None:
            return -1

        return getattr(app, "render_counter", -1)

    def _animating(self) -> bool:
        """Report whether visible dynamic content needs periodic redraws"""
        return self.overlay is None and (
            any(callable(v) for v in self._dynamic.values())
            or any(group.animated for group in self._visible_rows())
        )

    def _dynamic_ansi(self) -> str:
        """Render all dynamic zones into one ANSI block"""
        if not self._dynamic or self.overlay is not None:
            return ""

        w = self._width()
        key = (self._frame_id(), w, self._dynamic_version, self._static_tail_blank)
        cached = self._dyn_cache

        if cached is not None and cached[0] == key:
            return cached[1]

        dynamic = dict(self._dynamic)
        ordered = [key for key in self._dynamic_order if key in dynamic]
        ordered = [key for key in ordered if key not in ("working", "plan")]

        if "working" in dynamic:
            ordered.append("working")

        if "plan" in dynamic:
            ordered.append("plan")

        parts = [
            (key, self.bridge.to_ansi(self._resolve(value=dynamic[key]), w))
            for key in ordered
        ]
        chunks: list[str] = []

        for dynamic_key, part in parts:
            if not part:
                continue

            if (dynamic_key == "working" and chunks) or (
                dynamic_key == "plan" and "working" in self._dynamic and chunks
            ):
                chunks.append("\n")

            if part.endswith("\n"):
                chunks.append(part)
            else:
                chunks.append(part + "\n")

        body = "".join(chunks).rstrip("\n")

        if body:
            body = body.lstrip("\n")

            if not self._static_tail_blank:
                body = "\n" + body

        self._dyn_cache = (key, body)
        return body

    def _emit_static(self, write: Callable[[], None]) -> None:
        """Queue a static write above the live application frame"""
        if self.app is None:
            write()
            return

        loop = self._loop

        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None

            if running is not loop:
                loop.call_soon_threadsafe(lambda: self._emit_static(write=write))
                return

        if get_app_or_none() is None:
            write()
            return

        if len(self._static_queue) >= _STATIC_QUEUE_MAX:
            while len(self._static_queue) >= _STATIC_QUEUE_MAX:
                self._static_queue.popleft()

            logger.warning("static queue overflow, dropping old entries")

        self._static_queue.append(write)

        if self.overlay is not None:
            return

        self._schedule_static_flush()

    def _schedule_static_flush(self) -> None:
        """Schedule one terminal-safe static queue flush"""
        if self._static_flush_pending:
            return

        self._static_flush_pending = True

        try:
            run_in_terminal(self._drain_static)
        except RuntimeError:
            self._static_flush_pending = False
            self._drain_static()

    def _drain_static(self) -> None:
        """Execute all pending static output callbacks"""
        queue = self._static_queue

        while queue:
            write = queue.popleft()
            write()

        self._static_flush_pending = False

    def print_static(self, renderable: Any) -> None:
        """Print a Rich renderable permanently into scrollback"""
        self._static_tail_blank = _renderable_ends_blank(renderable=renderable)

        def _do() -> None:
            """Write the captured renderable to the terminal console"""
            self.term.print(renderable)

        self._emit_static(write=_do)

    def print_block(self, renderable: Any) -> None:
        """Print a top-level Rich block with consistent vertical spacing"""
        if not self._static_tail_blank:
            renderable = Group(Text(""), renderable)

        self.print_static(renderable=renderable)

    def print_block_raw(self, text: str) -> None:
        """Print a top-level ANSI block with consistent vertical spacing"""
        if text and not self._static_tail_blank:
            text = "\n" + text

        self.print_static_raw(text=text)

    def static_tail_blank(self) -> bool:
        """Report whether scrollback currently ends with a blank row"""
        return self._static_tail_blank

    def ensure_static_blank(self) -> None:
        """Ensure scrollback ends with one semantic blank row"""
        if not self._static_tail_blank:
            self.print_static(renderable="")

    def print_static_raw(self, text: str) -> None:
        """Print pre-rendered ANSI text permanently into scrollback"""
        self._static_tail_blank = _raw_ends_blank(text=text)

        def _do() -> None:
            """Write captured ANSI text to the original standard output"""
            sys.__stdout__.write(text)
            sys.__stdout__.flush()

        self._emit_static(write=_do)

    def set_status(self, text: str) -> None:
        """Update the framed status text"""
        self._status_text = text

        if self.overlay is None:
            self.invalidate()

    def set_queued_messages(self, messages: list[str]) -> None:
        """Replace the editable queued-message snapshot"""
        clean = [str(message) for message in messages if str(message).strip()]

        if clean == self._queued_messages:
            return

        self._queued_messages = clean
        self.invalidate()

    def _queued_capacity(self) -> int:
        """Return queued-message card capacity for the current terminal"""
        rows = self._term_rows()
        reserved = self._input_height() + 2 + self._below_height() + 1
        return max(2, min(3, ((rows + 1) // 2 - reserved) // 2))

    def _visible_queued_messages(self) -> list[tuple[str, bool]]:
        """Return visible queued messages and summary rows"""
        if self.overlay is not None or not self._queued_messages:
            return []

        cap = self._queued_capacity()
        hidden = max(0, len(self._queued_messages) - cap)
        visible = [(message, False) for message in self._queued_messages[-cap:]]

        if hidden:
            return [(tr(key="queue.more", n=hidden), True), *visible]

        return visible

    def _queued_fragments(self):
        """Build prompt-toolkit fragments for queued messages"""
        rows = self._visible_queued_messages()
        out: list[tuple[str, str]] = []
        width = max(1, self._width() - 6)
        card_count = sum(not summary for _message, summary in rows)
        card_index = 0

        for message, summary in rows:
            if out:
                out.append(("", "\n"))

            text = " ".join(message.split())

            if summary:
                out.append(("class:queue.summary", f"  {text}"))
                continue

            card_index += 1
            level = 3 - card_count + card_index
            out.extend(
                [
                    ("", "  "),
                    (
                        f"class:queue.card.{level}",
                        f" {clip_visible(s=text, width=width)} ",
                    ),
                ]
            )

        return out

    def _queued_height(self) -> int:
        """Return the visible queued-message card height"""
        return len(self._visible_queued_messages())

    def _mascot_answer_render(self) -> tuple[int, list[list[tuple[str, str]]]]:
        """Render and cache the mascot answer below input"""
        answer = getattr(self, "_mascot_answer", "")

        if not answer or self.overlay is not None:
            return 0, []

        indent = self._prompt_width()

        width = max(1, self._width() - indent)
        cache = getattr(self, "_mascot_md_cache", None)

        if cache is None or cache[0] != answer or cache[1] != width:
            lines = _render_mascot_markdown(text=answer, width=width)
            cache = (answer, width, lines)
            self._mascot_md_cache = cache

        lines = cache[2]

        return indent, lines

    def _mascot_answer_fragments(self):
        """Build prompt-toolkit fragments for the mascot answer"""
        indent, lines = self._mascot_answer_render()
        pad = " " * indent
        out: list[tuple[str, str]] = []

        for index, frags in enumerate(lines):
            if index:
                out.append(("", "\n"))

            if frags:
                style, text = frags[0]
                out.append((style, pad + text))
                out.extend(frags[1:])
            else:
                out.append(("", pad))

        return out

    def _mascot_answer_height(self) -> int:
        """Return the rendered mascot answer row count"""
        if self.input_buffer.text or not self._mascot_question:
            return 0

        return len(self._mascot_answer_render()[1])

    def _queue_edit_hint(self) -> str:
        """Return the queued-message edit hint when applicable"""
        if (
            self.overlay is not None
            or self.input_buffer.text
            or not self._queued_messages
        ):
            return ""

        return tr(key="queue.edit_hint")

    def set_goal(
        self,
        text: str,
        open_fn: Callable[[], None] | None = None,
        status: str = "idle",
    ) -> None:
        """Set or clear the persistent interactive goal row"""
        self._goal_text = " ".join(text.split())
        self._goal_status = status

        if self._goal_text:
            if open_fn is not None:
                self._goal_row = RowGroup(
                    label_fn=lambda: self._goal_text,
                    open_fn=open_fn,
                    kind="goal",
                )
        else:
            if self._row_focus == len(self._all_rows()):
                self._row_focus = -1

            self._goal_row = None

        self.invalidate()

    def attach_rows(self, key: str, group: RowGroup) -> None:
        """Attach one compact row group"""
        group.shell = self
        goal_focused = self._goal_row is not None and self._row_focus == len(self._all_rows())

        if key not in self._rows:
            self._rows_order.append(key)

            if goal_focused:
                self._row_focus += 1

        self._rows[key] = group
        self.invalidate()

    def detach_rows(self, key: str) -> None:
        """Detach one compact row group and repair focus state"""
        if key in self._rows:
            try:
                removed = self._rows_order.index(key)
            except ValueError:
                removed = -1

            del self._rows[key]
            self._rows_order = [k for k in self._rows_order if k != key]

            if removed >= 0 and self._row_focus >= 0:
                if removed < self._row_focus:
                    self._row_focus -= 1
                elif removed == self._row_focus:
                    self._row_focus = -1

            focus_count = len(self._rows_order)

            if self._goal_row is not None:
                focus_count += 1

            if self._row_focus >= focus_count:
                self._row_focus = max(-1, focus_count - 1)

            self._row_window_start = min(
                self._row_window_start,
                max(0, len(self._rows_order) - ROW_WINDOW_SIZE),
            )
            self.invalidate()

    def _all_rows(self) -> list[RowGroup]:
        """Return attached activity row groups in display order"""
        return [self._rows[k] for k in self._rows_order if k in self._rows]

    def _focus_rows(self) -> list[RowGroup]:
        """Return activity rows followed by the persistent goal row"""
        rows = self._all_rows()

        if self._goal_row is not None:
            rows.append(self._goal_row)

        return rows

    def _visible_row_entries(self) -> list[tuple[int, RowGroup]]:
        """Return visible row groups with absolute indices"""
        rows = self._all_rows()
        total = len(rows)

        if not total:
            self._row_window_start = 0
            return []

        start = min(self._row_window_start, max(0, total - ROW_WINDOW_SIZE))

        if self._row_focus >= 0:
            if self._row_focus < start:
                start = self._row_focus
            elif self._row_focus >= start + ROW_WINDOW_SIZE:
                start = self._row_focus - ROW_WINDOW_SIZE + 1

        start = max(0, min(start, max(0, total - ROW_WINDOW_SIZE)))
        self._row_window_start = start
        return list(enumerate(rows[start : start + ROW_WINDOW_SIZE], start=start))

    def _visible_rows(self) -> list[RowGroup]:
        """Return currently visible row groups"""
        return [group for _index, group in self._visible_row_entries()]

    def _hidden_row_summary(self) -> str:
        """Summarize row groups outside the visible window"""
        rows = self._all_rows()
        visible_indices = {i for i, _group in self._visible_row_entries()}
        hidden = [group for i, group in enumerate(rows) if i not in visible_indices]

        if not hidden:
            return ""

        agents = sum(group.summary_count for group in hidden if group.kind == "agent")
        tasks = sum(group.summary_count for group in hidden if group.kind == "task")
        other = sum(
            group.summary_count
            for group in hidden
            if group.kind not in ("agent", "task")
        )

        if agents and tasks:
            return tr(key="rows.more_both", agents=agents, tasks=tasks)

        if agents:
            return tr(key="rows.more_agents", n=agents)

        if tasks:
            return tr(key="rows.more_tasks", n=tasks)

        return tr(key="rows.more_items", n=other or len(hidden))
