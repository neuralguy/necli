from __future__ import annotations

from necli.core.ports.settings import SettingsPort


def _selected(*, settings: SettingsPort, key: str, default: list[str]) -> set[str]:
    """Return normalized block names from one display setting"""
    value = settings.get(key=key, default=default)

    if not isinstance(value, list):
        return set(default)

    return set(filter(None, (item.strip() for item in value if isinstance(item, str))))


def get_full_blocks(*, settings: SettingsPort, compact: bool) -> set[str]:
    """Return block names configured for complete display in one view mode"""

    if compact:
        return _selected(settings=settings, key="display_full_blocks_compact", default=[])

    return _selected(settings=settings, key="display_full_blocks_full", default=["*"])


def is_block_full(*, settings: SettingsPort, block_name: str, compact: bool) -> bool:
    """Report whether a named tool or thought block receives complete display"""
    name = block_name.strip()
    selected = get_full_blocks(settings=settings, compact=compact)
    return "*" in selected or name in selected


def set_full_blocks(*, settings: SettingsPort, compact: bool, blocks: set[str] | list[str]) -> None:
    """Persist block names configured for complete display in one view mode"""

    if compact:
        key = "display_full_blocks_compact"
    else:
        key = "display_full_blocks_full"

    settings.set_value(key=key, value=sorted(set(filter(None, (block.strip() for block in blocks)))))
