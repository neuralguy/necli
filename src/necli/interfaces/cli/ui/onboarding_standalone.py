from __future__ import annotations

import getpass
import sys

from necli.interfaces.cli.ui.menu import _panel_menu_direct, select_menu


class DirectOnboardingUi:
    """Use the existing direct terminal renderers before Shell startup."""

    async def select_menu(
        self,
        *,
        items: list[dict],
        current: int = 0,
        title: str = "",
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> int | None:
        return select_menu(
            items=items,
            current=current,
            title=title,
            allow_back=allow_back,
            allow_forward=allow_forward,
        )

    async def panel_menu(
        self,
        *,
        render_fn,
        hint_text: str,
        total: int,
        initial_selected: int = 0,
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> int | None:
        return _panel_menu_direct(
            render_fn=render_fn,
            stream=sys.stdout,
            hint_text=hint_text,
            total=total,
            initial_selected=initial_selected,
            allow_back=allow_back,
            allow_forward=allow_forward,
        )

    async def ask_text(self, *, label: str, password: bool = False) -> str | None:
        # Explicit terminal input, including echo suppression for credentials.
        try:
            if password:
                return getpass.getpass(prompt=label + " ")
            return input(label + " ")
        except (EOFError, KeyboardInterrupt):
            return None
