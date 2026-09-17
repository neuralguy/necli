"""Select the active interface language through an interactive command menu

Functions:
    lang_interactive: Opens the language picker and persists the selected language
"""

from commands.menus._style import card_menu
from config.i18n import (
    LANG_DISPLAY,
    SUPPORTED_LANGS,
    get_lang,
    set_lang,
    t,
)


async def lang_interactive() -> None:
    """Open the language picker and persist the selected language"""
    current = get_lang()

    if current in SUPPORTED_LANGS:
        selected = SUPPORTED_LANGS.index(current)
    else:
        selected = 0

    items = [
        {"label": LANG_DISPLAY.get(code, code), "hint": code, "active": code == current}
        for code in SUPPORTED_LANGS
    ]

    choice = await card_menu(
        items=items,
        title=t(key="lang.subtitle"),
        current=selected,
    )

    if choice is None:
        return

    code = SUPPORTED_LANGS[choice]

    if code != current:
        set_lang(lang=code)
