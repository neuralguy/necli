"""Persist per-block expansion settings for compact and full views

Functions:
    _selected: Returns normalized block names from one display setting
    get_full_blocks: Returns blocks configured for complete display in one view mode
    is_block_full: Reports whether one block receives complete display
    set_full_blocks: Persists blocks configured for complete display in one view mode
"""

from __future__ import annotations

from config import settings


def _selected(key: str, default: list[str]) -> set[str]:
    """Return normalized block names from one display setting"""
    value = settings.get(key=key, default=default)

    if not isinstance(value, list):
        return set(default)

    return set(filter(None, (item.strip() for item in value if isinstance(item, str))))


def get_full_blocks(*, compact: bool) -> set[str]:
    """Return block names configured for complete display in one view mode"""

    if compact:
        return _selected(key="display_full_blocks_compact", default=[])

    return _selected(key="display_full_blocks_full", default=["*"])


def is_block_full(block_name: str, *, compact: bool) -> bool:
    """Report whether a named tool or thought block receives complete display"""
    name = block_name.strip()
    selected = get_full_blocks(compact=compact)
    return "*" in selected or name in selected


def set_full_blocks(*, compact: bool, blocks: set[str] | list[str]) -> None:
    """Persist block names configured for complete display in one view mode"""

    if compact:
        key = "display_full_blocks_compact"
    else:
        key = "display_full_blocks_full"

    settings.set_value(key=key, value=sorted(set(filter(None, (block.strip() for block in blocks)))))
