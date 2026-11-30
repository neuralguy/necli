from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def lang_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open the language picker and persist the selected language"""
    current = ui.localization.get_lang()
    supported_langs = ("en", "ru")
    selected = supported_langs.index(current) if current in supported_langs else 0
    items = [
        {"label": code, "hint": code, "active": code == current}
        for code in supported_langs
    ]

    choice = await card_menu(
        items=items,
        title=ui.localization.t(key="lang.subtitle"),
        framed=True,
        current=selected,
        shell=shell,
        ui=ui,
    )

    if choice is None:
        return

    code = supported_langs[choice]

    if code != current:
        ui.localization.set_lang(lang=code)
