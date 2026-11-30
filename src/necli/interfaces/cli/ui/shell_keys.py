from __future__ import annotations

import time
from typing import TYPE_CHECKING

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.filters import Condition

from necli.interfaces.cli.ui.buffer_editing import _default_buffer_key
from necli.interfaces.cli.ui.clipboard_copy import copy_to_clipboard
from necli.interfaces.cli.ui.keybindings import KeyboardBindings
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_INTERRUPT
from necli.interfaces.cli.ui.text_layout import wrapped_cursor_position

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.dictation import Dictation


def _cycle_completion(buf, *, previous: bool) -> None:
    """Cycle selected completion candidates without exposing the empty slot"""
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

    if had_selection and state is not None and getattr(state, "current_completion", None) is None:
        move()


class ShellKeyBindings:
    """Register keyboard behavior against the owning shell"""

    def __init__(self, *, shell, dictation: Dictation | None = None) -> None:
        """Store the shell that owns input and presentation state"""
        self.shell = shell
        self.dictation = dictation

    def build(self) -> None:
        """Create keyboard handlers for shell input and overlays"""
        shell = self.shell
        kb = KeyboardBindings(overlay_active=lambda: shell.overlay is not None)
        shell.kb = kb

        def overlay_takes(*, key: str, event) -> bool:
            """Route a normalized key to the active overlay"""
            if shell.overlay is None:
                return False

            if key == "space" and shell.overlay.wants_text:
                key = " "

            return bool(shell.overlay.handle_key(key=key, event=event))

        @kb.add("escape")
        def escape(event) -> None:
            """Close an overlay or cancel its current action"""
            if overlay_takes(key="escape", event=event):
                shell.invalidate()
                return

            if shell.overlay is not None:
                shell.overlay.finish(result=None)
            elif self.dictation is not None:
                self.dictation.cancel()

            shell.invalidate()

        if self.dictation is not None:
            @kb.action(name="dictation", keep_overlay=False)
            def dictate(event) -> None:
                """Toggle dictation only in the main editor"""
                self.dictation.toggle()

        @kb.action(name="previous")
        def up(event) -> None:
            """Move upward through overlays, rows, completions, or history"""
            if overlay_takes(key="up", event=event):
                shell.invalidate()
                return

            if shell._row_focus >= 0:
                shell._row_focus -= 1
                shell.invalidate()
                return

            buf = shell.input_buffer

            if buf.complete_state:
                _cycle_completion(buf=buf, previous=True)
            elif shell._queued_messages and shell.on_edit_queued:
                text = shell.on_edit_queued()

                if text is not None:
                    if buf.text:
                        shell._recalled_queue_drafts.append(buf.text)

                    shell._recalled_queue_count += 1
                    shell._changing_queue_input = True
                    buf.text = text
                    buf.cursor_position = len(text)
                    shell._changing_queue_input = False
            else:
                position = wrapped_cursor_position(text=buf.text, cursor_position=buf.cursor_position, width=max(1, shell._width() - shell._prompt_width()), direction=-1)

                if position is None:
                    buf.auto_up()
                else:
                    buf.cursor_position = position

            shell.invalidate()

        @kb.action(name="next")
        def down(event) -> None:
            """Move downward through overlays, rows, completions, or history"""
            if overlay_takes(key="down", event=event):
                shell.invalidate()
                return

            groups = shell._focus_rows()
            buf = shell.input_buffer

            if shell._row_focus >= 0:
                shell._row_focus = min(len(groups) - 1, shell._row_focus + 1)
                shell.invalidate()
                return

            if buf.complete_state:
                _cycle_completion(buf=buf, previous=False)
                shell.invalidate()
                return

            if groups and not buf.text.strip():
                shell._row_focus = 0
            else:
                position = wrapped_cursor_position(text=buf.text, cursor_position=buf.cursor_position, width=max(1, shell._width() - shell._prompt_width()), direction=1)

                if position is None:
                    buf.auto_down()
                else:
                    buf.cursor_position = position

            shell.invalidate()

        @kb.action(name="submit")
        def enter(event) -> None:
            """Accept a selected UI item or submit the current input"""
            if overlay_takes(key="enter", event=event):
                shell.invalidate()
                return

            if shell._row_focus >= 0:
                groups = shell._focus_rows()

                if 0 <= shell._row_focus < len(groups):
                    groups[shell._row_focus].open()

                shell.invalidate()
                return

            buf = shell.input_buffer

            if buf.complete_state and buf.complete_state.current_completion:
                completion = buf.complete_state.current_completion
                # An already completed slash command is executable input,
                # not another completion to consume on Enter.
                if not (buf.text.strip().startswith("/") and buf.text.strip() == completion.text):
                    buf.apply_completion(completion=completion)
                    shell.invalidate()
                    return

            if buf.document.current_line_before_cursor.endswith("\\"):
                buf.delete_before_cursor(count=1)
                buf.insert_text(data="\n")
                shell.invalidate()
                return

            text = buf.text

            if text.strip() and self.dictation is not None:
                self.dictation.draft_submitted()

            shell._changing_queue_input = True

            try:
                buf.text = ""
                shell._submit_text(text=text)
            finally:
                shell._changing_queue_input = False

            if shell._recalled_queue_count:
                shell._recalled_queue_count -= 1

            if shell._recalled_queue_drafts:
                recalled = shell._recalled_queue_drafts.pop()
                shell._changing_queue_input = True
                buf.text = recalled
                buf.cursor_position = len(recalled)
                shell._changing_queue_input = False

            shell.invalidate()

        @kb.action(name="newline")
        def newline(event) -> None:
            """Insert a newline when the main input is active"""
            if shell.overlay is None:
                shell.input_buffer.insert_text(data="\n")
                shell.invalidate()

        @kb.action(name="delete_word_before")
        def alt_backspace(event) -> None:
            """Delete the previous word in the active input"""
            if overlay_takes(key="a-backspace", event=event):
                shell.invalidate()
                return

            _default_buffer_key(shell=shell, key="a-backspace", event=event)
            shell._restart_completion()
            shell.invalidate()

        @kb.action(name="interrupt")
        def ctrl_c(event) -> None:
            """Cancel the active overlay or interrupt work outside overlays"""
            if shell.overlay is not None:
                escape(event=event)
                return

            shell.submissions.put_nowait(item=(SUBMIT_INTERRUPT, None))

            shell.invalidate()

        @kb.action(name="exit")
        def ctrl_d(event) -> None:
            """Clear main input or confirm exit when it is empty"""
            if overlay_takes(key="c-d", event=event):
                shell.invalidate()
                return

            if shell.overlay is None and shell.input_buffer.text:
                shell.input_buffer.text = ""
                shell._confirm_exit_until = None
                shell.invalidate()
                return

            if shell.overlay is None:
                if shell._confirm_exit_active():
                    shell._confirm_exit_until = None
                    shell.submissions.put_nowait(item=(SUBMIT_EOF, None))
                else:
                    shell._confirm_exit_until = time.monotonic() + 3.0
                    shell.invalidate()

        @kb.action(name="mode")
        def tab(event) -> None:
            """Cycle through available interaction modes"""
            if overlay_takes(key="tab", event=event):
                shell.invalidate()
                return

            order = ("agent", "planning", "swarm")
            index = 0

            if shell.mode in order:
                index = order.index(shell.mode)

            shell.mode = order[(index + 1) % len(order)]

            if shell.on_mode_toggle:
                shell.on_mode_toggle(shell.mode)

            shell.invalidate()

        @kb.action(name="complete")
        def force_complete(event) -> None:
            """Force completion refresh for current input"""
            if overlay_takes(key="c-space", event=event):
                shell.invalidate()
                return

            shell._restart_completion()
            shell.invalidate()

        @kb.action(name="replay")
        def ctrl_o(event) -> None:
            """Run the replay callback outside the terminal UI"""
            if shell.on_ctrl_o:
                run_in_terminal(func=shell.on_ctrl_o)

            shell.invalidate()

        @kb.action(name="cut")
        def ctrl_x(event) -> None:
            """Cancel the focused task or cut the active input into the clipboard"""
            buf = shell.input_buffer

            if shell.overlay is not None:
                if not shell.overlay.wants_text:
                    overlay_takes(key="c-x", event=event)
                    shell.invalidate()
                    return

                buf = shell.overlay_buffer
            elif shell._row_focus >= 0:
                groups = shell._focus_rows()

                if shell._row_focus < len(groups):
                    groups[shell._row_focus].cancel()

                shell.invalidate()
                return

            if buf.text:
                text = buf.text

                if shell.overlay is None and shell.clipboard_text_transform is not None:
                    text = shell.clipboard_text_transform(text=text)

                error = copy_to_clipboard(text=text)

                if error is not None:
                    raise RuntimeError(f"Clipboard copy failed: {error}")

                shell._changing_queue_input = True

                try:
                    buf.reset()
                finally:
                    shell._changing_queue_input = False

            shell.invalidate()

        def navigation_handler(*, key):
            """Create a delegated input and overlay navigation handler"""
            def handle(event) -> None:
                """Delegate navigation to an overlay, scroll pane, or input buffer"""
                if overlay_takes(key=key, event=event):
                    shell.invalidate()
                    return

                if key == "pageup" and shell._poke_pane._overflowing and not shell.input_buffer.text:
                    shell._poke_pane.scroll_page(backward=True)
                    return

                if key == "pagedown" and shell._poke_pane._overflowing and not shell.input_buffer.text:
                    shell._poke_pane.scroll_page(backward=False)
                    return

                _default_buffer_key(shell=shell, key=key, event=event)

                if key in ("backspace", "delete", "c-delete"):
                    shell._restart_completion()

                shell.invalidate()

            return handle

        for name, key in (
            ("left", "left"), ("right", "right"), ("home", "home"), ("end", "end"),
            ("word_left", "c-left"), ("word_right", "c-right"),
            ("line_start", "c-a"), ("line_end", "c-e"),
            ("delete_line_before", "c-w"), ("clear_line_before", "c-u"),
            ("delete_line_after", "c-k"), ("page_up", "pageup"), ("page_down", "pagedown"),
            ("backspace", "backspace"), ("delete", "delete"), ("delete_word_after", "c-delete"),
        ):
            kb.action(name=name)(navigation_handler(key=key))

        for key in ("c-p", "c-n", "c-s", "c-r", "space", "f5"):
            kb.add(key, eager=True)(navigation_handler(key=key))

        kb.add("c-b", eager=True, filter=Condition(func=lambda: shell.overlay is not None))(
            navigation_handler(key="c-b")
        )

        @kb.add("<any>")
        def any_text(event) -> None:
            """Insert arbitrary text or forward it to an active overlay"""
            if shell.overlay is not None:
                if shell.overlay.wants_text:
                    shell.overlay_buffer.insert_text(data=event.data)
                else:
                    overlay_takes(key=event.data, event=event)

                shell.invalidate()
                return

            if shell._row_focus >= 0:
                shell._row_focus = -1

            shell.input_buffer.insert_text(data=event.data)
            shell.invalidate()
