"""Manage the shared API proxy through an interactive command menu

Functions:
    _validate: Reports whether a proxy URL starts with a supported scheme
    _validate_field: Returns a localized validation error for invalid proxy input
    proxy_interactive: Opens the proxy editor and applies or clears the configured proxy
"""

import config
from apis.agent_adapter import invalidate_api_llm
from commands.menus._style import card_menu, facts_line
from config import t as _
from ui import overlays


def _validate(url: str) -> bool:
    """Report whether a proxy URL starts with a supported scheme"""
    return url.lower().startswith(("http://", "https://", "socks://", "socks5://", "socks5h://"))


def _validate_field(raw: str) -> str | None:
    """Return a localized validation error for invalid proxy input"""

    if not raw:
        return None

    if _validate(url=raw):
        return None

    return _("proxy.invalid")


async def proxy_interactive() -> None:
    """Open the proxy editor and apply or clear the configured proxy"""

    while True:
        current = str(config.get(key="proxy", default=""))

        if current:
            shown = current
            status_style = "warning"
        else:
            shown = _("proxy.none")
            status_style = "muted"

        items = [
            {
                "label": _("proxy.set"),
                "hint": _("proxy.set_hint"),
                "icon": "✎",
                "icon_style": "accent",
            },
            {
                "label": _("proxy.clear"),
                "hint": _("proxy.clear_hint"),
                "icon": "✗",
                "icon_style": "error",
            },
        ]
        choice = await card_menu(
            items=items,
            title=_("proxy.title"),
            status=shown,
            status_style=status_style,
            facts=[facts_line(_("proxy.header"), _("proxy.schemes_hint"))],
        )

        if choice is None:
            return

        if choice == 0:
            raw = await overlays.ask_text(
                label=f"{_('proxy.enter')} (http://… / socks5://…):",
                validate=_validate_field,
            )

            if not raw:
                continue

            config.set_value(key="proxy", value=raw)
            invalidate_api_llm()
            continue

        if choice == 1:
            config.set_value(key="proxy", value="")
            invalidate_api_llm()
            continue
