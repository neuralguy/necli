from __future__ import annotations

import asyncio
import io
import sys
from collections.abc import Callable
from typing import Any

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app_or_none
from rich.console import Console, Group
from rich.text import Text

from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.rendering import (
    _raw_ends_blank,
    _renderable_ends_blank,
    ansi_rows,
    clip_ansi_tail,
)
from necli.interfaces.cli.ui.rows import RowGroup
from necli.interfaces.cli.ui.text_layout import clip_visible, visible_width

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

    def show_notice(self, renderable: Any) -> None:
        """Show a temporary command response in the dynamic output area"""
        if self._command_notice_timer is not None:
            self._command_notice_timer.cancel()

        self.set_dynamic(key="command_notice", renderable=renderable)

        def expire() -> None:
            """Remove the current command response after its display interval"""
            self._command_notice_timer = None
            self.clear_dynamic(key="command_notice")

        self._command_notice_timer = asyncio.get_running_loop().call_later(delay=3.0, callback=expire)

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
            "working" in self._dynamic
            or any(callable(v) for v in self._dynamic.values())
            or any(group.animated for group in self._visible_rows())
        )

    def _dynamic_ansi(self) -> str:
        """Render all dynamic zones into one ANSI block"""
        if not self._dynamic or self.overlay is not None:
            return ""

        w = self._width()
        key = (self._frame_id(), w, self._term_rows(), self._dynamic_version, self._static_tail_blank)
        cached = self._dyn_cache

        # A callback is volatile *between* prompt-toolkit frames, but it must
        # produce a consistent value within a single frame. Layout height and
        # content independently call this function; rendering them separately
        # is expensive and can even yield mismatched dimensions.
        # Without a running Application there is no frame clock, so callbacks
        # remain uncached for stand-alone renderers and tests.
        volatile = any(callable(value) for value in self._dynamic.values())
        if cached is not None and cached[0] == key and (self.app is not None or not volatile):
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

            if dynamic_key == "working" and chunks:
                chunks.append("\n")
            elif dynamic_key == "plan" and "working" in self._dynamic and chunks:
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

        body = self._clip_dynamic_rows(body=body)
        self._dyn_cache = (key, body)
        return body

    def _clip_dynamic_rows(self, *, body: str) -> str:
        """Keep the dynamic zone within the terminal by showing only its tail"""
        budget = self._dynamic_row_budget()

        if budget == 0:
            return ""

        total = ansi_rows(s=body)

        if total <= budget:
            return body

        if budget >= 2:
            # One budget row is spent on the hidden-row indicator
            visible = budget - 1
            tail, dropped = clip_ansi_tail(s=body, keep_rows=visible)
            indicator = f"{ansi_style(name='secondary', settings=self.ui.settings)}{tr(key='shell.more_lines', n=dropped)}\x1b[0m"
            return f"{indicator}\n{tail}"

        tail, _dropped = clip_ansi_tail(s=body, keep_rows=1)
        return tail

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

        # Dropping the oldest callback silently discards user-visible terminal
        # output while an overlay is open. Keep every write until drain; the
        # consumer already empties the queue as soon as terminal access resumes.
        self._static_queue.append(write)

        if self.overlay is not None:
            return

        self.invalidate()

    def _flush_static(self, app: Application) -> None:
        """Transfer queued scrollback before drawing the replacement live frame"""
        if self.overlay is not None or not self._static_queue:
            return

        app.renderer.erase()
        self._drain_static()
        app._request_absolute_cursor_position()

    def _drain_static(self) -> None:
        """Execute all pending static output callbacks"""
        queue = self._static_queue

        while queue:
            write = queue.popleft()
            write()

    def clear_terminal(self) -> None:
        """Clear the screen and scrollback before subsequent static output"""
        self.print_static_raw(text="\x1b[2J\x1b[H\x1b[3J")
        self._static_tail_blank = True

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

        if self.overlay is None or self.overlay.show_status:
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
        reserved = self._desired_input_height() + 2 + self._below_height() + 1
        return max(2, min(3, ((rows + 1) // 2 - reserved) // 2)) + 1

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
        """Build and cache prompt-toolkit fragments for queued messages"""
        if self.overlay is not None or not self._queued_messages:
            return []

        width = self._width()
        capacity = self._queued_capacity()
        settings = current_ui_settings()
        vertical = self.ui.settings.get(key="symbols.vertical")
        key = (
            width,
            capacity,
            len(self._queued_messages),
            tuple(self._queued_messages[-capacity:]),
            vertical,
            settings.get(key="symbols.ellipsis"),
            settings.get(key="language", default="en"),
        )
        cached = getattr(self, "_queued_cache", None)

        if cached is not None and cached[0] == key:
            return cached[1]

        rows = self._visible_queued_messages()
        indent = " " * min(2, max(0, width - 1))
        card_width = max(0, width - visible_width(s=indent) - 2)
        out: list[tuple[str, str]] = []
        card_count = sum(not summary for _message, summary in rows)
        card_index = 0
        number_width = len(str(len(self._queued_messages)))

        for message, summary in rows:
            if out:
                out.append(("", "\n"))

            text = " ".join(message.split())

            if summary:
                out.append(
                    (
                        "class:queue.summary",
                        indent + clip_visible(
                            s=text, width=max(0, width - visible_width(s=indent))
                        ),
                    )
                )
                continue

            card_index += 1
            number = len(self._queued_messages) - card_count + card_index
            prefix = clip_visible(
                s=f"{vertical} {number:>{number_width}}  ", width=card_width, tail=""
            )
            text_width = max(0, card_width - visible_width(s=prefix) - 1)
            preview = clip_visible(s=text, width=text_width)
            padding = " " * max(
                0, card_width - visible_width(s=prefix) - visible_width(s=preview)
            )
            out.extend(
                [
                    ("", indent),
                    ("class:queue.card class:queue.number", prefix),
                    ("class:queue.card", preview + padding),
                ]
            )

        self._queued_cache = (key, out)
        return out

    def _queued_height(self) -> int:
        """Return the visible queued-message card height without preparing previews"""
        if self.overlay is not None or not self._queued_messages:
            return 0

        count = len(self._queued_messages)
        capacity = self._queued_capacity()

        if count > capacity:
            return capacity + 1

        return count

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

    def set_mentor(
        self,
        text: str,
        open_fn: Callable[[], None] | None = None,
        status: str = "idle",
    ) -> None:
        """Set or clear the persistent interactive mentor row"""
        self._mentor_text = " ".join(text.split())
        self._mentor_status = status

        if self._mentor_text:
            if open_fn is not None:
                self._mentor_row = RowGroup(
                    label_fn=lambda: self._mentor_text,
                    open_fn=open_fn,
                    kind="mentor",
                )
        else:
            if self._row_focus == len(self._all_rows()):
                self._row_focus = -1

            self._mentor_row = None

        self.invalidate()

    def attach_rows(self, key: str, group: RowGroup, *, before_key: str | None = None) -> None:
        """Attach one compact row group"""
        group.shell = self
        mentor_focused = self._mentor_row is not None and self._row_focus == len(self._all_rows())

        if key not in self._rows:
            if before_key is not None and before_key in self._rows_order:
                position = self._rows_order.index(before_key)
                self._rows_order.insert(position, key)

                if self._row_focus >= position:
                    self._row_focus += 1

            else:
                self._rows_order.append(key)

                if mentor_focused:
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

            if self._mentor_row is not None:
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
        """Return activity rows followed by the persistent mentor row"""
        rows = self._all_rows()

        if self._mentor_row is not None:
            rows.append(self._mentor_row)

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
