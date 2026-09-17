"""Handle keyboard events for the interactive terminal shell

Classes:
    ShellKeyBindingMixin - Adds keyboard bindings to the interactive shell
        _build_keys - Creates and registers all shell key bindings

Functions:
    _cycle_completion - Moves through completion candidates without selecting the empty slot
"""

from __future__ import annotations

import time

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.key_binding import KeyBindings

from ui.buffer_editing import _default_buffer_key
from ui.submissions import SUBMIT_EOF, SUBMIT_INTERRUPT
from ui.text_layout import wrapped_cursor_position


def _cycle_completion(buf, *, previous: bool) -> None:
    """Move through completions without exposing prompt_toolkit's empty slot

    prompt_toolkit intentionally cycles ``first -> None -> last`` (and the
    reverse), where ``None`` means "restore the text before completion".  In
    this interface the menu is continuously visible while typing, so that
    intermediate state feels like a dead key press. Preserve the initial
    None -> first/last behavior, but skip None after a completion is selected
    """
    state = getattr(buf, "complete_state", None)

    if state is None:
        return

    had_selection = getattr(state, "current_completion", None) is not None

    if previous:
        move = buf.complete_previous
    else:
        move = buf.complete_next

    move()
    state = getattr(buf, "complete_state", None)

    if (
        had_selection
        and state is not None
        and getattr(state, "current_completion", None) is None
    ):
        move()


class ShellKeyBindingMixin:
    """Add keyboard bindings to the interactive shell"""

    def _build_keys(self) -> None:
        """Create and register all shell key bindings"""
        kb = KeyBindings()
        self.kb = kb

        def overlay_takes(key: str, event) -> bool:
            """Route a normalized key to the active overlay"""
            if self.overlay is None:
                return False

            if key == "space" and self.overlay.wants_text:
                key = " "

            return bool(self.overlay.handle_key(key, event))

        @kb.add("escape")
        def _esc(event):
            """Close the overlay or cancel its current action"""
            if overlay_takes("escape", event):
                self.invalidate()
                return

            if self.overlay is not None:
                self.overlay.finish(None)

            self.invalidate()

        @kb.add("up", eager=True)
        def _up(event):
            """Move upward through overlays, rows, completions, or history"""
            if overlay_takes("up", event):
                self.invalidate()
                return

            if self._row_focus >= 0:
                self._row_focus -= 1
                self.invalidate()
                return

            buf = self.input_buffer

            if buf.complete_state:
                _cycle_completion(buf=buf, previous=True)
            elif self._queued_messages and self.on_edit_queued:
                text = self.on_edit_queued()

                if text is not None:
                    if buf.text:
                        self._recalled_queue_drafts.append(buf.text)

                    self._recalled_queue_count += 1
                    self._changing_queue_input = True
                    buf.text = text
                    buf.cursor_position = len(text)
                    self._changing_queue_input = False
            else:
                cursor_position = wrapped_cursor_position(
                    text=buf.text,
                    cursor_position=buf.cursor_position,
                    width=max(1, self._width() - self._prompt_width()),
                    direction=-1,
                )

                if cursor_position is None:
                    buf.auto_up()
                else:
                    buf.cursor_position = cursor_position

            self.invalidate()

        @kb.add("down", eager=True)
        def _down(event):
            """Move downward through overlays, rows, completions, or history"""
            if overlay_takes("down", event):
                self.invalidate()
                return

            groups = self._focus_rows()
            buf = self.input_buffer

            if self._row_focus >= 0:
                self._row_focus = min(len(groups) - 1, self._row_focus + 1)
                self.invalidate()
                return

            if buf.complete_state:
                _cycle_completion(buf=buf, previous=False)
                self.invalidate()
                return

            # Empty input moves focus to rows while text preserves history navigation
            if groups and not buf.text.strip():
                self._row_focus = 0
            else:
                cursor_position = wrapped_cursor_position(
                    text=buf.text,
                    cursor_position=buf.cursor_position,
                    width=max(1, self._width() - self._prompt_width()),
                    direction=1,
                )

                if cursor_position is None:
                    buf.auto_down()
                else:
                    buf.cursor_position = cursor_position

            self.invalidate()

        @kb.add("enter", eager=True)
        def _enter(event):
            """Accept the active UI item or submit the current input"""
            if overlay_takes("enter", event):
                self.invalidate()
                return

            if self._row_focus >= 0:
                groups = self._focus_rows()

                if 0 <= self._row_focus < len(groups):
                    groups[self._row_focus].open()

                self.invalidate()
                return

            buf = self.input_buffer

            if buf.complete_state and buf.complete_state.current_completion:
                buf.apply_completion(buf.complete_state.current_completion)
                self.invalidate()
                return

            line = buf.document.current_line_before_cursor

            if line.endswith("\\"):
                buf.delete_before_cursor(count=1)
                buf.insert_text("\n")
                self.invalidate()
                return

            text = buf.text
            self._changing_queue_input = True

            try:
                buf.text = ""
                self._submit_text(text)
            finally:
                self._changing_queue_input = False

            if self._recalled_queue_count:
                self._recalled_queue_count -= 1

            if self._recalled_queue_drafts:
                recalled = self._recalled_queue_drafts.pop()
                self._changing_queue_input = True
                buf.text = recalled
                buf.cursor_position = len(recalled)
                self._changing_queue_input = False

            self.invalidate()

        @kb.add("escape", "enter", eager=True)
        def _newline(event):
            """Insert a newline into the main input when no overlay is active"""
            if self.overlay is None:
                self.input_buffer.insert_text("\n")
                self.invalidate()

        @kb.add("escape", "backspace", eager=True)
        def _alt_backspace(event):
            """Delete the previous word in the active input"""
            if overlay_takes("a-backspace", event):
                self.invalidate()
                return

            _default_buffer_key(shell=self, key="a-backspace", event=event)
            self._restart_completion()
            self.invalidate()

        @kb.add("c-c", eager=True)
        def _ctrl_c(event):
            """Cancel the overlay, clear input, or submit an interrupt"""
            if overlay_takes("c-c", event):
                self.invalidate()
                return

            if self.overlay is not None:
                self.overlay.finish(None)
                self.invalidate()
                return

            if self.input_buffer.text:
                self.input_buffer.reset()

                if self._recalled_queue_count:
                    self._recalled_queue_count -= 1

                if self._recalled_queue_drafts:
                    recalled = self._recalled_queue_drafts.pop()
                    self._changing_queue_input = True
                    self.input_buffer.text = recalled
                    self.input_buffer.cursor_position = len(recalled)
                    self._changing_queue_input = False
            else:
                self.submissions.put_nowait((SUBMIT_INTERRUPT, None))

            self.invalidate()

        @kb.add("c-d", eager=True)
        def _ctrl_d(event):
            """Confirm an end-of-input request when the main input is empty"""
            if overlay_takes("c-d", event):
                return

            if self.overlay is None and not self.input_buffer.text:
                if self._confirm_exit_active():
                    self._confirm_exit_until = None
                    self.submissions.put_nowait((SUBMIT_EOF, None))
                else:
                    self._confirm_exit_until = time.monotonic() + 3.0
                    self.invalidate()

        @kb.add("tab", eager=True)
        def _tab(event):
            """Cycle through the available interaction modes"""
            if overlay_takes("tab", event):
                self.invalidate()
                return

            order = ("agent", "planning", "swarm")

            if self.mode in order:
                idx = order.index(self.mode)
            else:
                idx = 0

            self.mode = order[(idx + 1) % len(order)]

            if self.on_mode_toggle:
                self.on_mode_toggle(self.mode)

            self.invalidate()

        @kb.add("c-space", eager=True)
        def _force_complete(event):
            """Force completion refresh for the current input"""
            if overlay_takes("c-space", event):
                self.invalidate()
                return

            self._restart_completion()
            self.invalidate()

        @kb.add("c-o", eager=True)
        def _ctrl_o(event):
            """Run the configured replay callback outside the terminal UI"""
            if self.on_ctrl_o:
                run_in_terminal(self.on_ctrl_o)

            self.invalidate()

        @kb.add("c-x", eager=True)
        def _ctrl_x(event):
            """Cancel the focused row or every cancellable background row"""
            if overlay_takes("c-x", event):
                self.invalidate()
                return

            groups = self._focus_rows()

            if self._row_focus >= 0:
                if 0 <= self._row_focus < len(groups):
                    groups[self._row_focus].cancel()

                self.invalidate()
                return

            for group in groups:
                group.cancel()

            self.invalidate()

        for key in (
            "left",
            "right",
            "home",
            "end",
            "c-left",
            "c-right",
            "c-a",
            "c-e",
            "c-w",
            "c-u",
            "c-k",
            "pageup",
            "pagedown",
            "backspace",
            "delete",
            "c-delete",
            "c-p",
            "c-n",
            "c-s",
            "space",
            "f5",
        ):

            def _make(k):
                """Create a handler for one delegated navigation key"""

                def _h(event):
                    """Delegate one navigation key to the overlay or input buffer"""
                    if overlay_takes(k, event):
                        self.invalidate()
                        return

                    if (
                        k == "pageup"
                        and self._poke_pane._overflowing
                        and not self.input_buffer.text
                    ):
                        self._poke_pane.scroll_page(backward=True)
                        return

                    if (
                        k == "pagedown"
                        and self._poke_pane._overflowing
                        and not self.input_buffer.text
                    ):
                        self._poke_pane.scroll_page(backward=False)
                        return

                    _default_buffer_key(shell=self, key=k, event=event)

                    if k in ("backspace", "delete", "c-delete"):
                        self._restart_completion()

                    self.invalidate()

                return _h

            kb.add(key, eager=True)(_make(key))

        @kb.add("<any>")
        def _any(event):
            """Insert arbitrary text or forward it to the active overlay"""
            if self.overlay is not None:
                data = event.data

                if self.overlay.wants_text:
                    self.overlay_buffer.insert_text(data)
                else:
                    overlay_takes(data, event)

                self.invalidate()
                return

            if self._row_focus >= 0:
                self._row_focus = -1

            self.input_buffer.insert_text(event.data)
            self.invalidate()
