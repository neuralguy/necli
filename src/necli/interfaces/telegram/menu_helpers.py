from collections.abc import Callable
from typing import TypeVar

from necli.interfaces.telegram.bridge import TelegramBridge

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


async def show_inline_menu(*, bridge: TelegramBridge, cb, text: str, reply_markup) -> None:
    """Edit the callback's menu or send a new menu when there is no edit target"""
    if cb is None:
        await bridge.send_immediate(text=text, reply_markup=reply_markup)
    else:
        await bridge.edit_inline_message(callback_query=cb, text=text, reply_markup=reply_markup)
