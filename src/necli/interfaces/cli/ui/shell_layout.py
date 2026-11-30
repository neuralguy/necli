from __future__ import annotations

import asyncio
import time
from itertools import groupby
from operator import itemgetter
from typing import Any

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.filters import Condition, has_completions, is_done
from prompt_toolkit.formatted_text import ANSI, FormattedText, to_formatted_text
from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import (
    ConditionalContainer,
    Container,
    DynamicContainer,
    ScrollOffsets,
)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.layout.menus import CompletionsMenuControl
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.processors import AppendAutoSuggestion, Transformation
from prompt_toolkit.layout.screen import Screen, WritePosition
from prompt_toolkit.layout.scrollable_pane import ScrollablePane
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.formatting import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
)
from necli.interfaces.cli.ui.keybindings import DEFAULT_KEYBINDS
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.rendering import ansi_rows
from necli.interfaces.cli.ui.terminal import term_size
from necli.interfaces.cli.ui.text_layout import (
    StandaloneMarkProcessor,
    WordWrapProcessor,
    _word_wrap_padding,
    _word_wrapped_rows,
    clip_visible,
    visible_width,
)

_COMPLETION_MIN_COLUMNS = 8


def _shrinkable_height(rows: int) -> Dimension:
    """Allow a layout block to give up rows when the input needs space"""
    return Dimension(preferred=rows, max=rows)


class _MascotHintProcessor:
    """Inject mascot text into an empty input buffer"""

    def __init__(self, get_text) -> None:
        """Store the mascot text provider"""
        self._get_text = get_text

    def apply_transformation(self, li):
        """Add mascot hint fragments to an empty first input line"""
        if li.lineno != 0 or li.document.text:
            return Transformation(fragments=li.fragments)

        text = self._get_text()

        if not text:
            return Transformation(fragments=li.fragments)

        width = getattr(li, "width", 0) or 0

        if width <= 0:
            return Transformation(fragments=[("class:mascot.hint", text)])

        chars = list(text)
        padding = _word_wrap_padding(chars=chars, width=width)
        fragments: list[tuple[str, str]] = []

        for index, char in enumerate(chars):
            pad = padding.get(index, 0)

            if pad:
                fragments.append(("class:mascot.hint", " " * pad))

            fragments.append(("class:mascot.hint", char))

        return Transformation(fragments=fragments)


class _PokeScrollablePane(ScrollablePane):
    """Present an oversized mascot exchange as one scrollable layout"""

    def __init__(self, content: Container, shell: Any) -> None:
        """Initialize mascot viewport state and scrolling filters"""
        self._shell = shell
        self._overflowing = False
        self._follow_end = True
        super().__init__(
            content=content,
            keep_cursor_visible=Condition(
                func=lambda: bool(self._shell.input_buffer.text)
            ),
            keep_focused_window_visible=Condition(
                func=lambda: bool(self._shell.input_buffer.text)
            ),
            max_available_height=10000,
            show_scrollbar=Condition(func=lambda: self._overflowing),
            display_arrows=False,
        )

    def reset(self) -> None:
        """Restore automatic following for a new or cleared mascot exchange"""
        self.vertical_scroll = 0
        self._overflowing = False
        self._follow_end = True

    def _content_height(self, width: int) -> int:
        """Return the virtual content height for one render width"""
        return self.content.preferred_height(
            width=width,
            max_available_height=self.max_available_height,
        ).preferred

    def _set_scroll(self, value: int, max_scroll: int) -> None:
        """Apply a bounded viewport offset and update follow state"""
        self.vertical_scroll = max(0, min(value, max_scroll))
        self._follow_end = self.vertical_scroll >= max_scroll
        self._shell.invalidate()

    def scroll_page(self, backward: bool) -> None:
        """Move the mascot viewport by one visible page"""
        visible_rows = max(1, self._shell._term_rows())
        content_width = max(1, self._shell._width() - 1)
        max_scroll = max(
            0,
            self._content_height(width=content_width) - visible_rows,
        )
        page_rows = max(1, visible_rows - 2)  # Viewport page size in rows

        if backward:
            self._set_scroll(
                value=self.vertical_scroll - page_rows,
                max_scroll=max_scroll,
            )
        else:
            self._set_scroll(
                value=self.vertical_scroll + page_rows,
                max_scroll=max_scroll,
            )

    def write_to_screen(
        self,
        screen: Screen,
        mouse_handlers: MouseHandlers,
        write_position: WritePosition,
        parent_style: str,
        erase_bg: bool,
        z_index: int | None,
    ) -> None:
        """Render the mascot viewport and install scrollbar interaction"""
        virtual_height = self._content_height(width=write_position.width)
        overflowing = virtual_height > write_position.height

        if overflowing:
            virtual_height = self._content_height(
                width=max(1, write_position.width - 1)
            )

        overflow_changed = overflowing != self._overflowing
        self._overflowing = overflowing
        max_scroll = max(0, virtual_height - write_position.height)

        if self._follow_end and not self._shell.input_buffer.text:
            self.vertical_scroll = max_scroll

        super().write_to_screen(
            screen=screen,
            mouse_handlers=mouse_handlers,
            write_position=write_position,
            parent_style=parent_style,
            erase_bg=erase_bg,
            z_index=z_index,
        )

        if self._overflowing:
            scrollbar_x = write_position.xpos + write_position.width - 1
            scrollbar_y = write_position.ypos
            visible_rows = write_position.height

            def handle_scrollbar(mouse_event: MouseEvent):
                """Scroll the mascot viewport from its visible scrollbar"""
                if mouse_event.event_type == MouseEventType.SCROLL_UP:
                    self._set_scroll(
                        value=self.vertical_scroll - 3,
                        max_scroll=max_scroll,
                    )
                    return None

                if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                    self._set_scroll(
                        value=self.vertical_scroll + 3,
                        max_scroll=max_scroll,
                    )
                    return None

                if mouse_event.button != MouseButton.LEFT:
                    return NotImplemented

                if mouse_event.event_type not in (
                    MouseEventType.MOUSE_DOWN,
                    MouseEventType.MOUSE_MOVE,
                ):
                    return NotImplemented

                relative_row = max(
                    0,
                    min(
                        mouse_event.position.y - scrollbar_y,
                        visible_rows - 1,
                    ),
                )
                track_rows = max(1, visible_rows - 1)
                target_scroll = round(
                    max_scroll * relative_row / track_rows
                )  # Target viewport offset in rows
                self._set_scroll(value=target_scroll, max_scroll=max_scroll)
                return None

            mouse_handlers.set_mouse_handler_for_range(
                x_min=scrollbar_x,
                x_max=scrollbar_x + 1,
                y_min=scrollbar_y,
                y_max=scrollbar_y + visible_rows,
                handler=handle_scrollbar,
            )

        if overflow_changed:
            app = get_app_or_none()

            if app is not None:
                app.invalidate()


class ShellLayoutMixin:
    """Add overlay lifecycle and layout construction to the shell"""

    async def run_overlay(self, overlay: Overlay) -> Any:
        """Run an overlay and restore the previous overlay afterward

        Nested overlays are stacked so closing a child restores its parent
        """
        loop = asyncio.get_running_loop()
        use_alternate_screen = (
            self.overlay is None
            and bool(getattr(overlay, "restore_input_to_bottom", False))
            and self.app is not None
            and get_app_or_none() is not None
        )
        overlay.shell = self
        overlay.future = loop.create_future()

        if self.overlay is not None:
            self._overlay_stack.append(self.overlay)

        self.overlay = overlay
        self.overlay_buffer.text = ""
        self._focus_for_overlay()

        if use_alternate_screen:
            await run_in_terminal(self._enter_overlay_screen)
        else:
            self.invalidate()

        try:
            return await overlay.future
        finally:
            if self._overlay_stack:
                self.overlay = self._overlay_stack.pop()
            else:
                self.overlay = None

            self.overlay_buffer.text = ""
            self._focus_for_overlay()

            if use_alternate_screen and self.overlay is None:
                await run_in_terminal(self._leave_overlay_screen)

            self.invalidate()

    def _enter_overlay_screen(self) -> None:
        """Enter the terminal alternate screen for a full-screen overlay"""
        app = self.app

        if app is None:
            return

        app.output.enter_alternate_screen()
        app.renderer.reset(leave_alternate_screen=False)
        app.output.flush()

    def _leave_overlay_screen(self) -> None:
        """Leave the alternate screen and flush pending static output"""
        app = self.app

        if app is None:
            return

        app.output.quit_alternate_screen()
        app.renderer.reset(leave_alternate_screen=False)

        if self._static_queue:
            self._drain_static()

        app.output.flush()

    def _focus_for_overlay(self) -> None:
        """Move input focus to the shared input window"""
        if self.app is None:
            return

        self.app.layout.focus(self.input_window)

    def _width(self) -> int:
        """Return the current terminal width"""
        if self.app is not None:
            return self.app.output.get_size().columns

        return term_size()[0]

    def _status_fragments(self):
        """Build the framed status line fragments"""
        w = self._width()

        if self._recalled_queue_count and self.overlay is None:
            text = tr(key="queue.recalled", n=self._recalled_queue_count)
            head = self.ui.settings.get(key="symbols.status_prefix")
            tail = max(0, w - visible_width(s=head) - visible_width(s=text) - 1)
            return [
                ("class:frame", head),
                ("class:queue.summary", text),
                ("class:frame", " " + self.ui.settings.get(key="symbols.horizontal") * tail),
            ]

        if self._queued_messages and self.overlay is None:
            return [("class:frame", self.ui.settings.get(key="symbols.horizontal") * w)]

        if self.overlay is not None and self.overlay.status_text is not None:
            text = self.overlay.status_text
        elif self.overlay is not None:
            text = self._status_text
        else:
            text = self._notice_text or self._status_text

        if not text:
            return [("class:frame", self.ui.settings.get(key="symbols.horizontal") * w)]

        if self._notice_text and self.overlay is None:
            text = clip_visible(s=text, width=max(1, w - 6))

        head = self.ui.settings.get(key="symbols.status_prefix")
        has_bar = all(
            m in text
            for m in (BAR_FILLED_START, BAR_FILLED_END, BAR_EMPTY_START, BAR_EMPTY_END)
        )

        if not has_bar:
            tail = max(0, w - visible_width(s=head) - visible_width(s=text) - 1)
            return [
                ("class:frame", head),
                ("class:status", text),
                ("class:frame", " " + self.ui.settings.get(key="symbols.horizontal") * tail),
            ]

        rest = text
        before, rest = rest.split(BAR_FILLED_START, 1)
        filled, rest = rest.split(BAR_FILLED_END, 1)
        _skip, rest = rest.split(BAR_EMPTY_START, 1)
        empty, after = rest.split(BAR_EMPTY_END, 1)
        used = (
            visible_width(s=head)
            + visible_width(s=before)
            + visible_width(s=filled)
            + visible_width(s=empty)
            + visible_width(s=after)
            + 1
        )
        return [
            ("class:frame", head),
            ("class:status", before),
            *to_formatted_text(value=ANSI(value=filled), style="class:bar-filled"),
            ("class:bar-empty", empty),
            ("class:status", after),
            ("class:frame", " " + self.ui.settings.get(key="symbols.horizontal") * max(0, w - used)),
        ]

    def _line_fragments(self):
        """Build the lower input frame with dictation status or history position"""
        if self.overlay is None:
            status = self.dictation.status()

            if status:
                head = self.ui.settings.get(key="symbols.status_prefix")
                width = max(1, self._width() - visible_width(s=head) - 1)
                text = clip_visible(s=status, width=width, tail=self.ui.settings.get(key="symbols.ellipsis"))
                return [
                    ("class:frame", head),
                    ("class:status", text),
                    ("class:frame", " " + self.ui.settings.get(key="symbols.horizontal") * (width - visible_width(s=text))),
                ]

        history_total = len(self.input_buffer._working_lines) - 1

        if (
            self.overlay is None
            and not self._queued_messages
            and not self._recalled_queue_count
            and self.input_buffer.working_index < history_total
        ):
            text = f"{history_total - self.input_buffer.working_index}/{history_total}"
            head = self.ui.settings.get(key="symbols.status_prefix")
            tail = max(0, self._width() - visible_width(s=head) - visible_width(s=text) - 1)
            return [
                ("class:frame", head),
                ("class:status", text),
                ("class:frame", " " + self.ui.settings.get(key="symbols.horizontal") * tail),
            ]

        return [("class:frame", self.ui.settings.get(key="symbols.horizontal") * self._width())]

    def _mode_prompt(self) -> str:
        """Return the prompt label for the current interaction mode"""
        if self.mode == "planning":
            return self.ui.settings.get(key="symbols.mode_planning")

        if self.mode == "swarm":
            return self.ui.settings.get(key="symbols.mode_swarm")

        return self.ui.settings.get(key="symbols.mode_agent")

    def _prompt_fragments(self):
        """Build the prompt fragments before the input window"""
        if self.overlay:
            return []

        out = [("class:mode", self._mode_prompt() + " "), ("class:arrow", self.ui.settings.get(key="symbols.prompt") + " ")]
        available = self._width() - 1 - sum(visible_width(s=text) for _style, text in out)

        if available < 0:
            return []

        hint = self._queue_edit_hint()

        if hint:
            out.append(("class:queue.hint", clip_visible(s=hint, width=available)))

        return out

    def _mascot_line_text(self) -> str:
        """Return mascot text shown in an empty input field"""
        if self._queue_edit_hint():
            return ""

        return getattr(self, "_mascot_question", "") or getattr(
            self, "_mascot_hint", ""
        )

    def _prompt_width(self) -> int:
        """Return the visible width of prompt fragments"""
        if self.overlay:
            return 0

        return sum(visible_width(s=text) for _style, text in self._prompt_fragments())

    def _term_rows(self) -> int:
        """Return the current terminal height"""
        if self.app is not None:
            return self.app.output.get_size().rows

        return term_size()[1]

    def _surrounding_height(self) -> int:
        """Return the requested height of the frame, queue, hints and spacers"""
        return (
            self._top_gap_rows()
            + self._queued_height()
            + self._status_height()
            + self._frame_height()
            + self._below_height()
            + 1  # One trailing spacer row below the hint area
        )

    def _fixed_layout_rows(self) -> int:
        """Return rows reserved outside the dynamic zone and completion menu"""
        return (
            self._surrounding_height()
            + self._input_height()
            + self._mascot_answer_height()
            + self._overlay_height()
        )

    def _completion_height_limit(self) -> int:
        """Limit the completion menu to the available space and input lift"""
        if self._width() < _COMPLETION_MIN_COLUMNS:
            return 0

        rows = self._term_rows()
        lift_cap = (rows + 1) // 2 - self._input_height() - 1 - self._below_height() - 1
        return max(0, min(lift_cap, rows - self._fixed_layout_rows() - 1))

    def _dynamic_row_budget(self) -> int:
        """Reserve fixed controls and active completions before clipping dynamic output"""
        available = self._term_rows() - self._fixed_layout_rows()

        if has_completions() and not is_done():
            completion_height = self._completion_height_limit()

            if completion_height:
                available -= completion_height + 1

        return max(0, available)

    def overlay_budget(self) -> int:
        """Return rows available to an overlay without displacing the layout"""
        used = (
            ansi_rows(s=self._dynamic_ansi())
            + self._top_gap_rows()
            + self._status_height()
            + self._frame_height()
            + self._below_height()
            + 1
        )
        rows = self._term_rows()
        available = rows - used - 1

        if getattr(self.overlay, "expand_height", False):
            return max(3, available)

        # Half-screen overlay limit in terminal rows
        half_screen = (rows + 1) // 2
        capped = half_screen - self._below_height() - 1
        return max(3, min(available, capped))

    def _confirm_exit_active(self) -> bool:
        """Report whether exit confirmation is still active"""
        return (
            self._confirm_exit_until is not None
            and time.monotonic() < self._confirm_exit_until
        )

    def _overlay_ansi(self) -> str:
        """Render and cache the active overlay as ANSI text"""
        overlay = self.overlay

        if overlay is None:
            return ""

        w = self._width()
        budget = self.overlay_budget()

        version = overlay.version()

        if version is None:
            frame_id = self._frame_id()
        else:
            frame_id = None

        appearance = getattr(self.ui.settings, "appearance_revision", None)
        theme_revision = appearance() if callable(appearance) else None

        key = (
            id(overlay),
            version,
            w,
            budget,
            frame_id,
            theme_revision,
        )
        cached = self._ovl_cache

        if cached is not None and cached[0] == key:
            return cached[1]

        r = overlay.render(width=w)

        if isinstance(r, str):
            text = r
        else:
            text = self.bridge.to_ansi(r, w)

        lines = text.rstrip("\n").split("\n")

        if len(lines) > budget:
            keep = max(1, budget - 1)
            more = tr(key="shell.more_lines", n=len(lines) - keep)
            lines = [*lines[:keep], f"{ansi_style(name='secondary', settings=self.ui.settings)}{' ' * self.ui.settings.get(key='spacing.menu_indent')}{more}\x1b[0m"]

        body = "\n".join(lines)
        self._ovl_cache = (key, body)
        return body

    def _overlay_fragments(self) -> FormattedText:
        """Reuse parsed overlay text and combine adjacent fragments with equal styles"""
        body = self._overlay_ansi()
        cached = getattr(self, "_ovl_fragments_cache", None)

        if cached is not None and cached[0] == body:
            return cached[1]

        fragments = FormattedText()

        for style, group in groupby(to_formatted_text(value=ANSI(value=body)), key=itemgetter(0)):
            fragments.append((style, "".join(fragment[1] for fragment in group)))

        self._ovl_fragments_cache = (body, fragments)
        return fragments

    def _overlay_height(self) -> int:
        """Return the rendered overlay height"""
        return ansi_rows(s=self._overlay_ansi())

    def _below_fragments(self):
        """Build fragments shown below the input frame"""
        prefix: list[tuple[str, str]] = []

        if self._confirm_exit_active():
            shortcut = self.ui.settings.get(key="keybinds", default={}).get("exit", DEFAULT_KEYBINDS["exit"])
            message = self.ui.localization.t(key="keybinds.exit_confirm", shortcut=shortcut)
            prefix = [("class:hint", f"\n{message}\n")]

        if self.overlay is not None:
            text = self._notice_text or self.overlay.hint()

            if text:
                margin = "\n" * self.overlay.hint_margin_rows
                return [*prefix, ("class:hint", margin + "  " + text)]

            return prefix

        out: list[tuple[str, str]] = []

        for absolute_index, group in self._visible_row_entries():
            focused = absolute_index == self._row_focus

            if focused:
                style = "class:row.sel"
                marker = self.ui.settings.get(key="symbols.prompt") + " "
            else:
                style = "class:row"
                marker = "  "

            out.append(
                (
                    style,
                    marker + group.label() + "\n",
                )
            )

        summary = self._hidden_row_summary()

        if summary:
            out.append(("class:row.summary", f"{' ' * self.ui.settings.get(key='spacing.menu_indent')}{self.ui.settings.get(key='symbols.ellipsis')} {summary}\n"))

        if self._mentor_text:
            width = max(0, self._width() - 7)
            mentor = clip_visible(s=self._mentor_text, width=width, tail="...")
            focused = self._row_focus == len(self._all_rows())
            marker = "  "

            if focused:
                marker = self.ui.settings.get(key="symbols.prompt") + " "
            style = f"class:mentor.{self._mentor_status}"

            if focused:
                style = f"{style}.sel"

            out.append((style, f"\n{marker}{self.ui.settings.get(key='symbols.mentor')} {mentor}\n"))

        return prefix + out

    def _below_height(self) -> int:
        """Return the height of content below the input frame"""
        extra = 0

        if self._confirm_exit_active():
            extra = 2

        if self.overlay is not None:
            if self._notice_text or self.overlay.hint():
                return extra + self.overlay.hint_margin_rows + 1

            return extra

        hidden_rows = 0

        if self._hidden_row_summary():
            hidden_rows = 1

        mentor_rows = 0

        if self._mentor_text:
            mentor_rows = 2

        return extra + len(self._visible_rows()) + hidden_rows + mentor_rows

    def _frame_height(self) -> int:
        """Return the lower input frame height for the current state"""
        if self.overlay is not None:
            return 0

        return 1

    def _status_height(self) -> int:
        """Reserve the status row for normal input and overlays that display it"""
        if self.overlay is not None:
            if not self.overlay.show_status:
                return 0

            if self.overlay.status_text is not None:
                width = max(1, self._width())
                cells = sum(visible_width(s=text) for _, text in self._status_fragments())
                return max(1, (cells + width - 1) // width)

        return 1

    def _dynamic_visible(self) -> bool:
        """Report whether dynamic output is currently visible"""
        return bool(self._dynamic) and self.overlay is None

    def _dynamic_gap_rows(self) -> int:
        """Return spacing rows after dynamic output"""
        if self._dynamic_visible():
            return self.ui.settings.get(key="spacing.dynamic_gap_rows")

        return 0

    def _top_gap_rows(self) -> int:
        """Return spacing rows before the lower UI zone"""
        if self.overlay is not None:
            return max(0, int(getattr(self.overlay, "top_margin_rows", 0)))

        return self._dynamic_gap_rows()

    def _desired_input_height(self) -> int:
        """Return the wrapped input height before accounting for surrounding rows"""
        if self.overlay is not None:
            return 0

        avail = max(1, self._width() - self._prompt_width())
        text = self.input_buffer.text

        if not text:
            hint = self._mascot_line_text()

            if hint:
                hint_rows = _word_wrapped_rows(text=hint, width=avail)
            else:
                hint_rows = 1

            return max(1, min(hint_rows, 10))

        rows = 0

        for line in text.split("\n"):
            rows += _word_wrapped_rows(text=line, width=avail)

        return max(1, min(rows, 10))

    def _input_height(self) -> int:
        """Keep at least one input row when the terminal cannot fit its surroundings"""
        if self.overlay is not None:
            return 0

        available = max(1, self._term_rows() - self._surrounding_height())
        return min(self._desired_input_height(), available)

    def _menu_max_height(self) -> int:
        """Return the maximum completion menu height"""
        used = ansi_rows(s=self._dynamic_ansi()) + self._fixed_layout_rows()
        return max(0, min(self._completion_height_limit(), self._term_rows() - used - 1))

    def _completions_menu(self):
        """Build the completion menu container"""
        return ConditionalContainer(
            content=Window(
                content=CompletionsMenuControl(),
                width=Dimension(min=_COMPLETION_MIN_COLUMNS),
                height=(lambda: Dimension(min=1, max=max(1, self._menu_max_height()))),
                scroll_offsets=ScrollOffsets(top=1, bottom=1),
                right_margins=[ScrollbarMargin(display_arrows=False)],
                dont_extend_width=True,
                dont_extend_height=True,
                style="class:completion-menu",
                z_index=10**8,
            ),
            filter=has_completions
            & ~is_done
            & Condition(lambda: self._menu_max_height() > 0),
        )

    def _active_layout_container(self) -> Container:
        """Select the normal root or expanded mascot viewport"""
        if (
            self._mascot_question
            and not self.input_buffer.text
            and self.overlay is None
        ):
            return self._poke_pane

        return self._shell_root

    def _build_layout(self) -> None:
        """Build and install the prompt-toolkit layout"""
        self.input_window = Window(
            BufferControl(
                buffer=self.input_buffer,
                focusable=True,
                input_processors=[
                    StandaloneMarkProcessor(),
                    WordWrapProcessor(),
                    AppendAutoSuggestion(),
                    _MascotHintProcessor(get_text=self._mascot_line_text),
                ],
            ),
            height=self._input_height,
            dont_extend_height=True,
            wrap_lines=True,
        )
        root = HSplit(
            [
                Window(
                    FormattedTextControl(lambda: ANSI(self._dynamic_ansi())),
                    height=(lambda: ansi_rows(s=self._dynamic_ansi())),
                    wrap_lines=False,
                ),
                Window(height=lambda: _shrinkable_height(rows=self._top_gap_rows())),
                Window(
                    FormattedTextControl(self._queued_fragments),
                    height=lambda: _shrinkable_height(rows=self._queued_height()),
                    wrap_lines=False,
                ),
                Window(
                    FormattedTextControl(self._status_fragments),
                    height=lambda: _shrinkable_height(rows=self._status_height()),
                    wrap_lines=True,
                ),
                VSplit(
                    [
                        Window(
                            FormattedTextControl(self._prompt_fragments),
                            width=self._prompt_width,
                            height=self._input_height,
                        ),
                        self.input_window,
                    ],
                    height=self._input_height,
                ),
                Window(
                    FormattedTextControl(self._mascot_answer_fragments),
                    height=lambda: _shrinkable_height(rows=self._mascot_answer_height()),
                    wrap_lines=False,
                ),
                Window(
                    FormattedTextControl(self._overlay_fragments),
                    height=self._overlay_height,
                    wrap_lines=False,
                ),
                Window(
                    FormattedTextControl(self._line_fragments),
                    height=lambda: _shrinkable_height(rows=self._frame_height()),
                ),
                self._completions_menu(),
                Window(
                    FormattedTextControl(self._below_fragments),
                    height=lambda: _shrinkable_height(rows=self._below_height()),
                    wrap_lines=False,
                ),
                Window(height=_shrinkable_height(rows=1)),
            ]
        )
        self._shell_root = root
        self._poke_pane = _PokeScrollablePane(content=root, shell=self)
        self.layout = Layout(
            container=DynamicContainer(get_container=self._active_layout_container)
        )
        self.layout.focus(self.input_window)
