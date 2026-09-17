"""Remove expired temporary runtime data while preserving user content

Constants:
    DAY: Defines a day in seconds for retention calculations

Objects:
    _MARKER: Locates the last-cleanup timestamp marker

Functions:
    maybe_cleanup: Runs startup cleanup when its interval has elapsed
    run_cleanup: Executes every cleanup category and returns freed bytes
    _clean_root_junk: Removes known obsolete root files
    _clean_empty_sessions: Removes unpinned session directories without user messages
    _is_empty_session_dir: Reports whether a session directory has no recoverable user history
    _clean_sessions: Removes expired sessions while retaining recent and pinned sessions
    _pinned_session_ids: Loads pins or reports unreadable state
    _clean_runs: Removes expired entries from a runtime subdirectory
    _clean_temp_files: Removes expired files and directories from a temporary subdirectory
    _ran_recently: Reports whether cleanup ran within its minimum interval
    _touch_marker: Persists the current cleanup time
    _dir_size: Calculates the readable byte size of a directory tree
    _rmtree: Removes a directory tree and reports freed bytes
    _unlink: Removes a file and reports freed bytes
    _human: Formats a byte count for logs
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from config.logger import logger
from config.paths import BASE_DIR

DAY = 24 * 60 * 60  # One day in seconds

_MARKER = BASE_DIR / ".last_cleanup"


def maybe_cleanup() -> None:
    """Run startup cleanup when its minimum interval has elapsed"""
    try:
        if not BASE_DIR.is_dir():
            return
        if _ran_recently():
            return
        freed = run_cleanup()
        _touch_marker()
        if freed:
            logger.info(f"Runtime data cleanup freed approximately {_human(n=freed)}")
    except Exception as error:
        logger.warning(f"Runtime data cleanup failed: {error}", exc_info=True)


def run_cleanup() -> int:
    """Execute every cleanup category and return the approximate freed bytes"""
    freed = 0
    freed += _clean_root_junk()
    freed += _clean_empty_sessions()
    freed += _clean_sessions()
    freed += _clean_runs(name="subagents", max_age_days=14)

    for name in ("clipboard_images", "uploads"):
        freed += _clean_temp_files(name=name, max_age_days=7)
    return freed




def _clean_root_junk() -> int:
    """Remove known obsolete files from the runtime data root"""
    freed = 0
    for name in (
        "_git_stats.py",
        "api_providers.json",
        "diff_target.txt",
        "docx_reference.docx",
    ):
        path = BASE_DIR / name
        if path.is_file():
            freed += _unlink(path=path)
    return freed




def _clean_empty_sessions() -> int:
    """Remove unpinned session directories without user messages"""
    base = BASE_DIR / "sessions"
    if not base.is_dir():
        return 0
    pinned = _pinned_session_ids()
    if pinned is None:
        logger.warning("data_cleanup: skipped empty-session cleanup because pins are unreadable")
        return 0
    freed = 0
    for child in base.iterdir():
        if not child.is_dir() or child.name in pinned:
            continue
        if _is_empty_session_dir(path=child):
            logger.info(f"Removing empty session directory {child.name[:20]}")
            freed += _rmtree(path=child)
    return freed


def _is_empty_session_dir(path: Path) -> bool:
    """Report whether a session directory has no recoverable user history"""
    history_path = path / "history.json"
    if not history_path.exists():
        return True
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        if data.get("compressed_stats"):
            return False
        return all(msg.get("role") != "user" for msg in data.get("messages", []))
    except (json.JSONDecodeError, OSError) as exc:
        # A corrupt/unreadable history is data to preserve for recovery, not
        # evidence that the session is empty. Deleting it here loses user data
        logger.warning(f"Preserving unreadable session {path.name}: {exc}")
        return False


def _clean_sessions() -> int:
    """Remove expired sessions while retaining recent and pinned sessions"""
    base = BASE_DIR / "sessions"
    if not base.is_dir():
        return 0
    pinned = _pinned_session_ids()
    if pinned is None:
        logger.warning("data_cleanup: skipped session cleanup because pins are unreadable")
        return 0
    entries = []
    for child in base.iterdir():
        if not child.is_dir():
            continue
        try:
            mtime = child.stat().st_mtime
        except OSError:
            continue
        entries.append((mtime, child))
    entries.sort(key=lambda x: x[0], reverse=True)
    protected_recent = {p for _, p in entries[:100]}
    cutoff = time.time() - 30 * DAY  # Session retention cutoff in seconds
    freed = 0
    for mtime, path in entries:
        if path in protected_recent:
            continue
        if path.name in pinned:
            continue
        if mtime >= cutoff:
            continue
        freed += _rmtree(path=path)
    return freed


def _pinned_session_ids() -> set[str] | None:
    """Return pins or report when unreadable state makes deletion unsafe"""
    path = BASE_DIR / "pinned_sessions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            logger.warning(f"Preserving sessions because {path} is not a JSON array")
            return None
        return {str(item) for item in data}
    except FileNotFoundError:
        return set()
    except (json.JSONDecodeError, OSError, TypeError, ValueError) as error:
        logger.warning(f"Preserving sessions because pins are unreadable: {error}")
        return None




def _clean_runs(name: str, max_age_days: int) -> int:
    """Remove expired entries from one runtime subdirectory"""
    base = BASE_DIR / name
    if not base.is_dir():
        return 0
    cutoff = time.time() - max_age_days * DAY
    freed = 0
    for child in base.iterdir():
        try:
            if child.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        if child.is_dir():
            freed += _rmtree(path=child)
        else:
            freed += _unlink(path=child)
    return freed




def _clean_temp_files(name: str, max_age_days: int) -> int:
    """Remove expired files and directories from one temporary subdirectory"""
    base = BASE_DIR / name
    if not base.is_dir():
        return 0
    cutoff = time.time() - max_age_days * DAY
    freed = 0
    for child in base.iterdir():
        try:
            if child.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        if child.is_file():
            freed += _unlink(path=child)
        else:
            freed += _rmtree(path=child)
    return freed




def _ran_recently() -> bool:
    """Report whether cleanup ran within its minimum interval"""

    try:
        return (time.time() - _MARKER.stat().st_mtime) < DAY
    except OSError:
        return False


def _touch_marker() -> None:
    """Persist the current cleanup time"""

    try:
        _MARKER.write_text(str(int(time.time())), encoding="utf-8")
    except OSError as error:
        logger.warning(f"Cleanup marker write failed: {error}", exc_info=True)




def _dir_size(path: Path) -> int:
    """Calculate the readable byte size of a directory tree"""
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda _e: None):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                continue
    return total


def _rmtree(path: Path) -> int:
    """Remove a directory tree and return the freed readable byte count"""
    size = _dir_size(path=path)

    try:
        shutil.rmtree(path)
    except OSError as error:
        logger.warning(f"Runtime directory removal failed for {path}: {error}")
        return 0

    return size


def _unlink(path: Path) -> int:
    """Remove a file and return its freed byte count"""

    try:
        size = os.lstat(path).st_size
    except OSError:
        size = 0
    try:
        path.unlink(missing_ok=True)
        return size
    except OSError as error:
        logger.warning(f"Runtime file removal failed for {path}: {error}", exc_info=True)
        return 0


def _human(n: int) -> str:
    """Format a byte count for cleanup logs"""
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            if unit == "B":
                return f"{val:.0f}{unit}"

            return f"{val:.1f}{unit}"
        val /= 1024
    return f"{val:.1f}GB"
