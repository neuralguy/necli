from __future__ import annotations

import sys
from collections.abc import Callable

from necli.interfaces.cli.ui.menu import _panel_menu_direct, select_menu


class DirectOnboardingUi:
    """Use the existing direct terminal renderers before Shell startup."""

    async def select_menu(
        self, *, items: list[dict], current: int = 0, title: str = "",
    ) -> int | None:
        """Read a selection from the standalone list menu"""
        return select_menu(items=items, current=current, title=title)

    async def panel_menu(
        self, *, render_fn: Callable[[int], str], hint_text: str,
        total: int, background_fn: Callable[[int], str], initial_selected: int = 0,
    ) -> int | None:
        """Read a selection from the standalone panel menu"""
        return await _panel_menu_direct(
            render_fn=render_fn, stream=sys.stdout, hint_text=hint_text,
            total=total, initial_selected=initial_selected, background_fn=background_fn,
        )
