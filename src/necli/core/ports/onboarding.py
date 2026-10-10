from __future__ import annotations

from collections.abc import Callable
from typing import Protocol


class OnboardingUi(Protocol):
    """Provide initial setup widgets before the interactive Shell exists."""

    async def select_menu(
        self,
        *,
        items: list[dict],
        current: int = 0,
        title: str = "",
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> int | None: ...

    async def panel_menu(
        self,
        *,
        render_fn: Callable[[int], str],
        hint_text: str,
        total: int,
        initial_selected: int = 0,
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> int | None: ...

    async def ask_text(
        self,
        *,
        label: str,
        password: bool = False,
    ) -> str | None: ...
