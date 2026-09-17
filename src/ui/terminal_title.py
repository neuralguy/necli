"""Manage terminal window titles and activity indicators

Objects:
    _STATUS_EMOJI - Maps activity states to title glyphs

Functions:
    set_activity_status - Stores a validated activity state and returns it
    activity_emoji - Returns the glyph for an explicit or current activity state
    set_terminal_title - Writes a sanitized terminal title when terminal output supports it
    reset_terminal_title - Restores the generic terminal title
    session_title - Builds a session title from activity, directory, and conversation title
    set_session_terminal_title - Updates the current activity state and terminal session title
"""

import os
import sys

from config.i18n import t
from config.logger import logger

_STATUS_EMOJI = {
    "idle": "∼",
    "working": "⚙︎",
    "poll": "?",
    "done": "✓",
}


def set_activity_status(status: str) -> str:
    """Store a validated activity state and return it"""

    if status not in _STATUS_EMOJI:
        status = "idle"

    set_activity_status.current_status = status
    return status


set_activity_status.current_status = "idle"


def activity_emoji(status: str | None = None) -> str:
    """Return the glyph for an explicit or current activity state"""

    if status is None:
        status = set_activity_status.current_status

    return _STATUS_EMOJI.get(status, _STATUS_EMOJI["idle"])


def set_terminal_title(title: str) -> None:
    """Write a sanitized terminal title when terminal output supports it"""

    if not title:
        return

    out = getattr(sys, "__stdout__", None) or sys.stdout

    if out is None:
        return

    isatty = getattr(out, "isatty", None)

    if not callable(isatty) or not isatty():
        return

    if os.environ.get("TERM") == "dumb":
        return

    safe = str(title).replace("\x1b", "").replace("\x07", "").replace("\n", " ").strip()

    if not safe:
        return

    try:
        out.write(f"\033]2;{safe}\007")
        out.flush()
    except OSError:
        logger.debug("Terminal title write failed", exc_info=True)
        return

    return None


def reset_terminal_title() -> None:
    """Restore the generic terminal title"""
    set_terminal_title(title="Terminal")
    return None


def session_title(session, status: str | None = None) -> str:
    """Build a session title from activity, directory, and conversation title"""
    title = getattr(session, "title", "").strip()

    if not title:
        title = t(key="sh.new_chat")

    cwd = os.path.basename(os.getcwd()) or os.getcwd()
    return f"{activity_emoji(status=status)} {cwd} — {title}"


def set_session_terminal_title(session, status: str | None = None) -> None:
    """Update the current activity state and terminal session title"""

    if status is not None:
        set_activity_status(status=status)

    set_terminal_title(title=session_title(session=session, status=status))
    return None
