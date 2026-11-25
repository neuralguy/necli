from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    import msvcrt
else:
    import os
    import select
    import termios
    import tty


def _normalize(ch: str) -> str:
    """Map menu navigation characters and control keys to normalized names"""

    if ch in ("\r", "\n"):
        return "enter"

    if ch in ("\x03", "\x04"):
        return "ctrl-c"

    if ch == "\x10":
        return "ctrl-p"

    if ch in ("q", "Q"):
        return "ctrl-c"

    if ch == "j":
        return "down"

    if ch == "k":
        return "up"

    return ch


def _normalize_text(ch: str) -> str:
    """Map text-input control keys to normalized names without menu aliases"""

    if ch in ("\r", "\n"):
        return "enter"

    if ch in ("\x03", "\x04"):
        return "ctrl-c"

    if ch == "\x10":
        return "ctrl-p"

    if ch in ("\x7f", "\b"):
        return "backspace"

    return ch


def _read_utf8_char(fd: int) -> str:
    """Read one UTF-8 character from a POSIX file descriptor"""
    first = os.read(fd, 1)

    if not first:
        return ""

    first_byte = first[0]

    if first_byte < 0x80:
        return first.decode("utf-8", errors="replace")

    if 0xC0 <= first_byte <= 0xDF:
        continuation_bytes = 1
    elif 0xE0 <= first_byte <= 0xEF:
        continuation_bytes = 2
    elif 0xF0 <= first_byte <= 0xF7:
        continuation_bytes = 3
    else:
        continuation_bytes = 0

    if continuation_bytes:
        encoded = first + os.read(fd, continuation_bytes)
    else:
        encoded = first

    return encoded.decode("utf-8", errors="replace")


def _read_key_raw(fd: int, *, text_input: bool = False) -> str:
    """Read one normalized key from a POSIX file descriptor already in raw mode"""
    ch = _read_utf8_char(fd=fd)

    if ch == "\x1b":
        if not select.select([fd], [], [], 0.02)[0]:
            return "escape"

        rest = os.read(fd, 8).decode("utf-8", errors="replace")

        if rest.startswith("[") and len(rest) >= 2:
            return {
                "A": "up",
                "B": "down",
                "C": "right",
                "D": "left",
            }.get(rest[1], rest[1])

        return "escape"

    if text_input:
        return _normalize_text(ch=ch)

    return _normalize(ch=ch)


def _read_key(*, text_input: bool = False) -> str:
    """Read one normalized key and convert interrupts to cancellation"""
    try:
        return _read_key_impl(text_input=text_input)
    except KeyboardInterrupt:
        return "ctrl-c"


def _read_key_impl(*, text_input: bool = False) -> str:
    """Read one normalized key through the active platform backend"""

    if _IS_WIN:
        ch = msvcrt.getwch()

        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            return {
                "H": "up",
                "P": "down",
                "M": "right",
                "K": "left",
                "G": "home",
                "O": "end",
                "I": "page-up",
                "Q": "page-down",
            }.get(code, "")

        if ch == "\x1b":
            if not msvcrt.kbhit():
                return "escape"

            prefix = msvcrt.getwch()

            if prefix not in ("[", "O"):
                return "escape"

            code = msvcrt.getwch()
            return {
                "A": "up",
                "B": "down",
                "C": "right",
                "D": "left",
                "H": "home",
                "F": "end",
            }.get(code, "")

        if text_input:
            return _normalize_text(ch=ch)

        return _normalize(ch=ch)

    return _read_key_raw(fd=sys.stdin.fileno(), text_input=text_input)


@contextmanager
def raw_mode() -> Iterator[None]:
    """Temporarily place POSIX standard input in terminal raw mode"""

    if _IS_WIN:
        yield
        return

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)

    try:
        tty.setraw(fd)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)


def _drain_keys(*, text_input: bool) -> str:
    """Collapse buffered key input to the latest actionable key"""
    last = _read_key(text_input=text_input)

    if last in ("enter", "ctrl-c", "escape"):
        return last

    if _IS_WIN:
        while msvcrt.kbhit():
            key = _read_key(text_input=text_input)

            if key in ("enter", "ctrl-c", "escape"):
                return key

            last = key

        return last

    fd = sys.stdin.fileno()

    while select.select([fd], [], [], 0)[0]:
        key = _read_key(text_input=text_input)

        if key in ("enter", "ctrl-c", "escape"):
            return key

        last = key

    return last


def wait_for_key(*, timeout: float | None) -> bool:
    """Wait for input without blocking past the requested timeout"""
    if _IS_WIN:
        deadline = None

        if timeout is not None:
            deadline = time.monotonic() + timeout

        while not msvcrt.kbhit():
            if deadline is not None and time.monotonic() >= deadline:
                return False

            time.sleep(0.025)

        return True

    try:
        return bool(select.select([sys.stdin.fileno()], [], [], timeout)[0])
    except OSError:
        return True


def drain_keys() -> str:
    """Drain buffered menu-navigation keys"""
    return _drain_keys(text_input=False)


def drain_text_keys() -> str:
    """Drain buffered text-editing keys"""
    return _drain_keys(text_input=True)
