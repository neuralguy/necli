"""Track terminal focus by consuming focus-reporting control sequences

Constants:
    _FOCUS_IN - Identifies the terminal sequence emitted when focus enters the window
    _FOCUS_OUT - Identifies the terminal sequence emitted when focus leaves the window
    ENABLE_SEQ - Enables terminal focus reporting while prompt input owns raw mode
    DISABLE_SEQ - Disables terminal focus reporting before prompt input leaves raw mode

Objects:
    _focused - Stores the most recently reported terminal focus state

Functions:
    is_terminal_focused - Returns the current focus state or no value when the terminal has not reported one
    mark_focused - Stores a focus-reporting event
    reset_focus_state - Clears the current focus state
    strip_focus_sequences - Removes focus events from terminal input and updates focus state
    _write_seq - Writes a terminal control sequence when standard output is interactive
    enable_focus_reporting - Enables terminal focus reporting
    disable_focus_reporting - Disables terminal focus reporting and clears focus state
    bind_focus_reporting_to_raw_mode - Wraps prompt input mode transitions with focus-reporting control
    wrap_input_for_focus_tracking - Intercepts VT100 parser input so focus events do not become keystrokes
"""

from __future__ import annotations

import contextlib
import sys

from prompt_toolkit.input.vt100 import Vt100Input

from config.logger import logger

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


def _write_seq(seq: str) -> None:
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
        logger.debug("Terminal focus control sequence write failed", exc_info=True)
        return


def enable_focus_reporting() -> None:
    """Enable terminal focus reporting"""
    _write_seq(seq=ENABLE_SEQ)


def disable_focus_reporting() -> None:
    """Disable terminal focus reporting and clear focus state"""
    _write_seq(seq=DISABLE_SEQ)
    reset_focus_state()


def bind_focus_reporting_to_raw_mode(base_input) -> bool:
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
            enable_focus_reporting()

            try:
                yield
            finally:
                state["raw"] -= 1
                disable_focus_reporting()

    @contextlib.contextmanager
    def cooked_mode_wrapper(*args, **kwargs):
        """Pause focus reporting for the duration of a cooked-mode context"""
        paused = state["raw"] > 0

        if paused:
            _write_seq(seq=DISABLE_SEQ)

        try:
            with cooked_mode(*args, **kwargs):
                yield
        finally:
            if paused:
                _write_seq(seq=ENABLE_SEQ)

    base_input.raw_mode = raw_mode_wrapper
    base_input.cooked_mode = cooked_mode_wrapper
    return True


def wrap_input_for_focus_tracking(base_input):
    """Intercept VT100 parser input so focus events do not become keystrokes"""

    if not isinstance(base_input, Vt100Input):
        return None

    parser = base_input.vt100_parser
    inner_feed = parser.feed

    def feed(data: str) -> None:
        """Forward one input chunk after removing terminal focus events"""
        inner_feed(strip_focus_sequences(data=data))

    parser.feed = feed
    return base_input
