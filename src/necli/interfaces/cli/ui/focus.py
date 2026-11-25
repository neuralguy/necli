from __future__ import annotations

import contextlib
import sys

if sys.platform != "win32":
    from prompt_toolkit.input.vt100 import Vt100Input

_FOCUS_IN = "\x1b[I"
_FOCUS_OUT = "\x1b[O"

ENABLE_SEQ = "\x1b[?1004h"
DISABLE_SEQ = "\x1b[?1004l"

_focused: bool | None = None


def is_terminal_focused() -> bool | None:
    """Return the current focus state or no value when no event has been reported"""
    return _focused


def mark_focused(focused: bool) -> None:
    """Store a focus-reporting event"""
    global _focused
    _focused = focused


def reset_focus_state() -> None:
    """Clear the current focus state"""
    global _focused
    _focused = None


def strip_focus_sequences(data: str, on_event=mark_focused) -> str:
    """Remove complete focus events from an input chunk and update focus state"""

    if _FOCUS_IN not in data and _FOCUS_OUT not in data:
        return data

    pieces: list[str] = []
    i = 0

    while True:
        a = data.find(_FOCUS_IN, i)
        b = data.find(_FOCUS_OUT, i)

        if a == -1 and b == -1:
            pieces.append(data[i:])
            break

        if a != -1 and (b == -1 or a < b):
            pieces.append(data[i:a])
            on_event(True)
            i = a + len(_FOCUS_IN)
        else:
            pieces.append(data[i:b])
            on_event(False)
            i = b + len(_FOCUS_OUT)

    return "".join(pieces)


def _write_seq(seq: str, *, diagnostics) -> None:
    """Write a terminal control sequence when standard output is interactive"""
    out = getattr(sys, "__stdout__", None) or sys.stdout

    if out is None:
        return

    isatty = getattr(out, "isatty", None)

    if not callable(isatty) or not isatty():
        return

    try:
        out.write(seq)
        out.flush()
    except OSError:
        diagnostics.record(level="debug", event_name="terminal.focus_write_failed", message="Terminal focus control sequence write failed", values={})
        return


def enable_focus_reporting(*, diagnostics) -> None:
    """Enable terminal focus reporting"""
    _write_seq(seq=ENABLE_SEQ, diagnostics=diagnostics)


def disable_focus_reporting(*, diagnostics) -> None:
    """Disable terminal focus reporting and clear focus state"""
    _write_seq(seq=DISABLE_SEQ, diagnostics=diagnostics)
    reset_focus_state()


def bind_focus_reporting_to_raw_mode(base_input, *, diagnostics) -> bool:
    """Wrap prompt input mode transitions with focus-reporting control"""
    raw_mode = getattr(base_input, "raw_mode", None)
    cooked_mode = getattr(base_input, "cooked_mode", None)

    if not callable(raw_mode) or not callable(cooked_mode):
        return False

    state = {"raw": 0}

    @contextlib.contextmanager
    def raw_mode_wrapper(*args, **kwargs):
        """Enable focus reporting for the duration of a raw-mode context"""

        with raw_mode(*args, **kwargs):
            state["raw"] += 1
            enable_focus_reporting(diagnostics=diagnostics)

            try:
                yield
            finally:
                state["raw"] -= 1
                disable_focus_reporting(diagnostics=diagnostics)

    @contextlib.contextmanager
    def cooked_mode_wrapper(*args, **kwargs):
        """Pause focus reporting for the duration of a cooked-mode context"""
        paused = state["raw"] > 0

        if paused:
            _write_seq(seq=DISABLE_SEQ, diagnostics=diagnostics)

        try:
            with cooked_mode(*args, **kwargs):
                yield
        finally:
            if paused:
                _write_seq(seq=ENABLE_SEQ, diagnostics=diagnostics)

    base_input.raw_mode = raw_mode_wrapper
    base_input.cooked_mode = cooked_mode_wrapper
    return True


def wrap_input_for_focus_tracking(base_input):
    """Intercept VT100 parser input so focus events do not become keystrokes"""

    if sys.platform == "win32" or not isinstance(base_input, Vt100Input):
        return None

    parser = base_input.vt100_parser
    inner_feed = parser.feed

    def feed(data: str) -> None:
        """Forward one input chunk after removing terminal focus events"""
        inner_feed(strip_focus_sequences(data=data))

    parser.feed = feed
    return base_input
