from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import TextIO

from prompt_toolkit.application import Application
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output


class TerminalApplication(Application):
    """Present complete terminal frames through synchronized output"""

    def _redraw(self, render_as_done: bool = False) -> None:
        """Hide intermediate frame updates from supporting VT terminals"""
        if not isinstance(self.output, Vt100_Output):
            super()._redraw(render_as_done=render_as_done)
            return

        self.output.write_raw(data="\x1b[?2026h")

        try:
            super()._redraw(render_as_done=render_as_done)
        finally:
            self.output.write_raw(data="\x1b[?2026l")
            self.output.flush()


class TerminalBackground:
    """Own an OSC background query and restore the captured terminal color"""

    def __init__(self, *, output: TextIO) -> None:
        """Initialize isolated background state for one terminal session"""
        self._output = output
        self._original: str | None = None
        self._applied: str | None = None
        self._pending = ""
        self._deadline: float | None = None
        self._closed = False

    def _write(self, *, value: str) -> None:
        """Flush an OSC command directly to the terminal"""
        self._output.write(f"\x1b]11;{value}\x1b\\")
        self._output.flush()

    def update(self, *, color: str) -> None:
        """Query once and apply theme changes only after a timely color response"""
        if self._closed or not self._output.isatty():
            return

        if self._deadline is None:
            self._deadline = time.monotonic() + 1.0
            self._write(value="?")

        if self._original is not None and self._applied != color:
            self._write(value=color)
            self._applied = color

    def feed(self, *, data: str, forward: Callable[[str], None]) -> None:
        """Consume fragmented OSC background replies without consuming other input"""
        data = self._pending + data
        self._pending = ""
        prefix = "\x1b]11;"

        while data:
            if data.startswith(prefix):
                end = data.find("\x07", len(prefix))
                terminator_length = 1
                st_end = data.find("\x1b\\", len(prefix))

                if st_end >= 0 and (end < 0 or st_end < end):
                    end = st_end
                    terminator_length = 2

                if end < 0:
                    if len(data) <= 128:
                        self._pending = data
                        return

                    forward(data)
                    return

                value = data[len(prefix):end]
                channels = value.removeprefix("rgb:").split("/")
                valid = value.startswith("rgb:") and len(channels) == 3

                for channel in channels:
                    valid = valid and 1 <= len(channel) <= 4 and all(
                        character in "0123456789abcdefABCDEF" for character in channel
                    )

                if (
                    valid and self._original is None and not self._closed
                    and self._deadline is not None and time.monotonic() <= self._deadline
                ):
                    self._original = value

                data = data[end + terminator_length:]
                continue

            if prefix.startswith(data):
                self._pending = data
                return

            end = data.find("\x1b", 1)

            if end < 0:
                end = len(data)

            forward(data[:end])
            data = data[end:]

    def flush(self, *, forward: Callable[[str], None]) -> None:
        """Release an incomplete escape prefix after the input parser timeout"""
        pending = self._pending
        self._pending = ""

        if pending:
            forward(pending)

    def restore(self) -> None:
        """Restore the exact captured color after a background was applied"""
        self._closed = True

        if self._applied is not None:
            self._write(value=self._original)
            self._applied = None


def term_size() -> tuple[int, int]:
    """Return terminal columns and rows with a non-terminal fallback"""

    try:
        sz = os.get_terminal_size()
        return sz.columns, sz.lines
    except OSError:
        return 80, 24


def detect_color_depth() -> ColorDepth:
    """Select prompt-toolkit color depth from terminal environment variables"""

    if os.environ.get("UI_COLOR_DEPTH"):
        name = os.environ["UI_COLOR_DEPTH"].strip().lower()
        table = {
            "1": ColorDepth.DEPTH_1_BIT,
            "mono": ColorDepth.DEPTH_1_BIT,
            "4": ColorDepth.DEPTH_4_BIT,
            "16": ColorDepth.DEPTH_4_BIT,
            "8": ColorDepth.DEPTH_8_BIT,
            "256": ColorDepth.DEPTH_8_BIT,
            "24": ColorDepth.DEPTH_24_BIT,
            "truecolor": ColorDepth.DEPTH_24_BIT,
        }

        if name in table:
            return table[name]

    colorterm = os.environ.get("COLORTERM", "").lower()

    if colorterm in ("truecolor", "24bit"):
        return ColorDepth.DEPTH_24_BIT

    term = os.environ.get("TERM", "").lower()

    if "256" in term or "direct" in term:
        return ColorDepth.DEPTH_8_BIT

    if not term or term == "dumb":
        return ColorDepth.DEPTH_1_BIT

    return ColorDepth.DEPTH_4_BIT


def color_system_for(depth: ColorDepth) -> str:
    """Map prompt-toolkit color depth to the matching Rich color system"""
    return {
        ColorDepth.DEPTH_1_BIT: "standard",
        ColorDepth.DEPTH_4_BIT: "standard",
        ColorDepth.DEPTH_8_BIT: "256",
        ColorDepth.DEPTH_24_BIT: "truecolor",
    }[depth]
