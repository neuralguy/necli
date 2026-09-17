"""Locate patch anchors for absolute line numbers in diff previews

Objects:
    _LOCATE_CACHE - Caches recently read files by modification time and size

Functions:
    _read_file_cached - Reads one file through the bounded metadata cache
    locate_find_in_file - Returns the first one-based line containing patch find text
"""

from __future__ import annotations

import os

from agent.workspace import resolve_path
from config.logger import logger

_LOCATE_CACHE: dict[str, tuple[float, int, str]] = {}


def _read_file_cached(abs_path: str) -> str | None:
    """Read one file through the bounded modification-time and size cache"""

    try:
        st = os.stat(abs_path)
        cached = _LOCATE_CACHE.get(abs_path)

        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return cached[2]

        with open(abs_path, encoding="utf-8", errors="replace") as f:
            content = f.read()

        if len(_LOCATE_CACHE) >= 32:
            _LOCATE_CACHE.pop(next(iter(_LOCATE_CACHE)))

        _LOCATE_CACHE[abs_path] = (st.st_mtime, st.st_size, content)
        return content
    except OSError:
        logger.debug(f"Diff preview file read failed for {abs_path}", exc_info=True)
        return None


def locate_find_in_file(file_path: str, find_text: str) -> int:
    """Return the first one-based line containing patch find text or one"""

    if not file_path or not find_text:
        return 1

    try:
        p = resolve_path(path=file_path)

        if not p.exists():
            return 1

        content = _read_file_cached(abs_path=str(p))

        if content is None:
            return 1
    except (OSError, ValueError):
        logger.debug(
            f"Diff preview path resolution failed for {file_path}",
            exc_info=True,
        )
        return 1

    idx = content.find(find_text)

    if idx < 0:
        first_line = next((ln for ln in find_text.split("\n") if ln.strip()), "")

        if first_line:
            idx = content.find(first_line)

        if idx < 0:
            return 1

    return content.count("\n", 0, idx) + 1
