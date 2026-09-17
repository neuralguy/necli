"""Persist pinned session identifiers

Objects:
    _PATH: Locates the pinned-session JSON file
    _LOCK: Serializes pin toggles
    _load_failed: Prevents writes after an unreadable file was replaced with empty state in memory

Functions:
    _load: Reads pinned session identifiers
    _save: Persists pinned session identifiers
    get_pinned: Returns pinned session identifiers
    toggle: Toggles one session identifier and returns its persisted state
"""

import json
import threading

from config.atomic import atomic_write_json
from config.logger import logger
from config.paths import BASE_DIR

_PATH = BASE_DIR / "pinned_sessions.json"
_LOCK = threading.RLock()
_load_failed = False


def _load() -> set[str]:
    """Read pinned session identifiers without exposing mutable shared state"""
    global _load_failed
    if not _PATH.exists():
        _load_failed = False
        return set()
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("root must be a JSON array")
        _load_failed = False
        return {str(x) for x in data}
    except (json.JSONDecodeError, OSError, ValueError) as error:
        _load_failed = True
        logger.warning(f"Pinned-session load failed: {error}")
        return set()


def _save(ids: set[str]) -> bool:
    """Persist pinned session identifiers unless the source file was unreadable"""

    if _load_failed:
        logger.warning(f"Refusing to overwrite unreadable pinned-session file: {_PATH}")
        return False
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path=_PATH, data=sorted(ids))
        return True
    except OSError as error:
        logger.warning(f"Pinned-session save failed: {error}")
        return False


def get_pinned() -> set[str]:
    """Return pinned session identifiers"""
    return _load()


def toggle(sid: str) -> bool:
    """Toggle one session identifier and return its persisted state"""
    with _LOCK:
        ids = _load()
        if _load_failed:
            return sid in ids

        if sid in ids:
            ids.discard(sid)

            if _save(ids=ids):
                return False

            return True

        ids.add(sid)

        if _save(ids=ids):
            return True

        return False
