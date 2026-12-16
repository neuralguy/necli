from __future__ import annotations

from collections.abc import Callable
from typing import Protocol


class OnboardingUi(Protocol):
    """Provide initial setup widgets before the interactive Shell exists."""

    async def select_menu(
        self, *, items: list[dict], current: int = 0, title: str = "",
    ) -> int | None:
        """Return the selected list item or None on cancellation"""
        ...

    async def panel_menu(
        self, *, render_fn: Callable[[int], str], hint_text: str,
        total: int, background_fn: Callable[[int], str], initial_selected: int = 0,
    ) -> int | None:
        """Return the selected panel item or None on cancellation"""
        ...
