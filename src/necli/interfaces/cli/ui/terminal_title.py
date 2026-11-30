import os
import sys

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.shared.localization import Localization


def set_activity_status(status: str) -> str:
    """Store a validated activity state and return it"""

    if status not in ("idle", "working", "waiting", "poll", "done"):
        status = "idle"

    set_activity_status.current_status = status
    return status


set_activity_status.current_status = "idle"


def activity_emoji(status: str | None = None) -> str:
    """Return the glyph for an explicit or current activity state"""

    if status is None:
        status = set_activity_status.current_status

    icons = ui_for_render().get(path="activity_icons")
    return icons.get(status, icons["idle"])


def set_terminal_title(title: str, *, diagnostics) -> None:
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
        diagnostics.record(level="debug", event_name="terminal.title_write_failed", message="Terminal title write failed", values={})
        return

    return None


def reset_terminal_title(*, diagnostics) -> None:
    """Restore the generic terminal title"""
    set_terminal_title(title="Terminal", diagnostics=diagnostics)
    return None


def session_title(session, status: str | None = None, *, localization: Localization) -> str:
    """Build a session title from activity, directory, and conversation title"""
    title = getattr(session, "title", "").strip()

    if not title:
        title = localization.t(key="sh.new_chat")

    cwd = os.path.basename(os.getcwd()) or os.getcwd()
    title = f"{cwd} — {title}"
    icon = activity_emoji(status=status)

    if icon:
        return f"{icon} {title}"

    return title


def set_session_terminal_title(session, status: str | None = None, *, localization: Localization, diagnostics) -> None:
    """Update the current activity state and terminal session title"""

    if status is not None:
        status = set_activity_status(status=status)

    set_terminal_title(title=session_title(session=session, status=status, localization=localization), diagnostics=diagnostics)
    return None
