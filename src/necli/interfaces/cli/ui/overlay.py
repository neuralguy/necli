from __future__ import annotations

import asyncio
from typing import Any

from necli.interfaces.cli.ui.buffer_editing import edit_buffer_key
from necli.interfaces.cli.ui.shell_contracts import ShellBufferHost


class Overlay:
    """Define one temporary widget that owns the terminal lower region"""

    wants_text: bool = False
    top_margin_rows: int = 0
    hint_margin_rows: int = 0
    expand_height: bool = False
    restore_input_to_bottom: bool = False
    show_status: bool = False
    status_text: str | None = None

    def __init__(self) -> None:
        """Initialize detached overlay state"""
        self.shell: ShellBufferHost | None = None
        self.future: asyncio.Future | None = None

    def render(self, width: int) -> Any:
        """Produce the overlay body as a Rich object or ANSI string"""
        raise NotImplementedError

    def background_color(self) -> str | None:
        """Return a temporary terminal background while this overlay is active"""
        return None

    def hint(self) -> str:
        """Produce the key-hint line shown beneath the overlay"""
        return ""

    def handle_key(self, key: str, event) -> bool:
        """Handle one normalized key and report whether it was consumed"""
        return False

    def on_text_changed(self, text: str) -> None:
        """Receive overlay-buffer text updates when the overlay accepts text"""

    def version(self) -> Any:
        """Return a state marker used to reuse an unchanged rendered body"""
        return None

    def finish(self, result: Any) -> None:
        """Resolve the overlay result future when it is still pending"""

        if self.future is not None and not self.future.done():
            self.future.set_result(result)

    @property
    def text(self) -> str:
        """Read the current overlay input text"""

        if self.shell is None:
            return ""

        return self.shell.overlay_buffer.text

    @text.setter
    def text(self, value: str) -> None:
        """Replace the current overlay input text"""

        if self.shell is None:
            return

        self.shell.overlay_buffer.text = value

    def invalidate(self) -> None:
        """Request a shell redraw when the overlay is attached"""

        if self.shell is None:
            return

        self.shell.invalidate()

    def edit_text_key(self, key: str) -> bool:
        """Apply a standard editing key to the attached overlay buffer"""

        if self.shell is None:
            return False

        return edit_buffer_key(buf=self.shell.overlay_buffer, key=key)
