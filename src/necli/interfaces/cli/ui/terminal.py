from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable

from prompt_toolkit.application import Application
from prompt_toolkit.input import Input
from prompt_toolkit.output import ColorDepth, Output
from prompt_toolkit.output.vt100 import Vt100_Output

if sys.platform == "win32":
    from prompt_toolkit.input.win32 import Vt100ConsoleInputReader, Win32Input
    from prompt_toolkit.output.windows10 import Windows10_Output
else:
    from prompt_toolkit.input.vt100 import Vt100Input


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
    """Own terminal background and cursor colors for one session"""

    def __init__(self, *, output: Output) -> None:
        """Initialize isolated background state for one terminal session"""
        self._output = output
        self._original: dict[str, str] = {}
        self._applied: dict[str, str] = {}
        self._requested: set[str] = set()
        self._pending = ""
        self._deadline: float | None = None
        self._closed = False

    def _write(self, *, code: str, value: str) -> None:
        self._output.write_raw(data=f"\x1b]{code};{value}\x1b\\")
        self._output.flush()

    def update(self, *, color: str, cursor: str | None = None) -> None:
        """Query once and apply theme colors only after capturing each original"""
        if self._closed:
            return

        if self._deadline is None:
            self._deadline = time.monotonic() + 1.0
            self._requested = {"11"} if cursor is None else {"11", "12"}
            for code in sorted(self._requested):
                self._write(code=code, value="?")

        for code, value in (("11", color), ("12", cursor)):
            if value is not None and code in self._original and self._applied.get(code) != value:
                self._write(code=code, value=value)
                self._applied[code] = value

    def feed(self, *, data: str, forward: Callable[[str], None]) -> None:
        """Consume fragmented OSC color replies without consuming other input"""
        data = self._pending + data
        self._pending = ""
        prefixes = {f"\x1b]{code};": code for code in self._requested}

        while data:
            prefix = next((prefix for prefix in prefixes if data.startswith(prefix)), "")
            if prefix:
                code = prefixes[prefix]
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
                    valid and code not in self._original and not self._closed
                    and self._deadline is not None and time.monotonic() <= self._deadline
                ):
                    self._original[code] = value

                data = data[end + terminator_length:]
                continue

            if any(prefix.startswith(data) for prefix in prefixes):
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
        """Restore exactly the terminal colors that were changed"""
        self._closed = True

        for code in self._applied:
            self._write(code=code, value=self._original[code])
        self._applied.clear()


def bind_terminal_background(*, input: Input, output: Output) -> TerminalBackground | None:
    """Filter OSC color replies through the active VT input and output backends"""
    if output.stdout is None or not output.stdout.isatty():
        return None

    if sys.platform == "win32":
        if not isinstance(input, Win32Input) or not isinstance(output, Windows10_Output):
            return None

        reader = input.console_input_reader

        if not isinstance(reader, Vt100ConsoleInputReader):
            return None

        parser = reader._vt100_parser
    else:
        if not isinstance(input, Vt100Input) or not isinstance(output, Vt100_Output):
            return None

        parser = input.vt100_parser

    background = TerminalBackground(output=output)
    inner_feed = parser.feed
    inner_flush = parser.flush

    def feed(data: str) -> None:
        """Remove terminal color replies before keyboard parsing"""
        background.feed(data=data, forward=inner_feed)

    def flush() -> None:
        """Preserve Escape key handling when an OSC prefix is incomplete"""
        background.flush(forward=inner_feed)
        inner_flush()

    parser.feed = feed
    parser.flush = flush
    return background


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
