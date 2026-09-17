"""Define the base contract for temporary terminal overlays

Classes:
    Overlay - Defines rendering, input handling, lifecycle, and text editing for one overlay
        __init__ - Initializes detached overlay state
        render - Produces the overlay body
        hint - Produces the overlay key-hint line
        handle_key - Handles one normalized key event
        on_text_changed - Receives overlay-buffer text updates
        version - Returns a render-cache version marker
        finish - Resolves the overlay result future
        text - Reads the overlay input buffer
        text - Writes the overlay input buffer
        invalidate - Requests a shell redraw
        edit_text_key - Applies standard text editing to the overlay buffer
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ui.buffer_editing import edit_buffer_key

if TYPE_CHECKING:
    from ui.shell import Shell


class Overlay:
    """Define one temporary widget that owns the terminal lower region"""

    wants_text: bool = False
    top_margin_rows: int = 0
    expand_height: bool = False
    restore_input_to_bottom: bool = False

    def __init__(self) -> None:
        """Initialize detached overlay state"""
        self.shell: Shell | None = None
        self.future: asyncio.Future | None = None

    def render(self, width: int) -> Any:
        """Produce the overlay body as a Rich object or ANSI string"""
        raise NotImplementedError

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
