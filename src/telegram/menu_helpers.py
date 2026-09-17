"""Provide shared filtering and pagination operations for Telegram menus

Objects:
    _Entry: Represents one filtered menu entry type

Functions:
    clamp_page: Clamps a page number to the available page range
    filter_entries: Filters entries by case-insensitive query tokens
"""

from collections.abc import Callable
from typing import TypeVar

_Entry = TypeVar("_Entry")


def clamp_page(page: int, total_pages: int) -> int:
    """Clamp a page number to the available page range"""
    return max(0, min(page, total_pages - 1))


def filter_entries(
    entries: list[_Entry],
    query: str,
    haystack_of: Callable[[_Entry], str],
) -> list[_Entry]:
    """Filter entries by case-insensitive query tokens"""
    tokens = query.casefold().split()

    if not tokens:
        return entries

    filtered_entries = []

    for item in entries:
        normalized_haystack = haystack_of(item).casefold()

        if all(token in normalized_haystack for token in tokens):
            filtered_entries.append(item)

    return filtered_entries
