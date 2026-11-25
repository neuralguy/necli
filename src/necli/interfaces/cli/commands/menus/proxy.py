from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _validate(url: str) -> bool:
    """Report whether a proxy URL starts with a supported scheme"""
    return url.lower().startswith(("http://", "https://", "socks://", "socks5://", "socks5h://"))


def _validate_field(raw: str, *, ui: UiDependencies) -> str | None:
    """Return a localized validation error for invalid proxy input"""

    if not raw:
        return None

    if _validate(url=raw):
        return None

    return ui.localization.t(key="proxy.invalid")


async def proxy_interactive(
    *, services: FrontendServices, ui: UiDependencies, shell: Shell
) -> None:
    """Open the proxy editor and apply or clear the configured proxy"""

    translate = ui.localization.t

    while True:
        current = str(services.settings.get(key="proxy", default=""))

        if current:
            shown = current
            status_style = "warning"
        else:
            shown = translate(key="proxy.none")
            status_style = "muted"

        items = [
            {
                "label": translate(key="proxy.set"),
                "hint": translate(key="proxy.set_hint"),
                "icon": ui.settings.get(key="menu_icons.edit"),
                "icon_style": "accent",
            },
            {
                "label": translate(key="proxy.clear"),
                "hint": translate(key="proxy.clear_hint"),
                "icon": ui.settings.get(key="menu_icons.deny"),
                "icon_style": "error",
            },
        ]
        choice = await card_menu(
            items=items,
            title=translate(key="proxy.title"),
            status=shown,
            status_style=status_style,
            facts=[facts_line(translate(key="proxy.header"), translate(key="proxy.schemes_hint"), ui=ui)],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        if choice == 0:
            raw = await overlays.ask_text(
                label=f"{translate(key='proxy.enter')} (http://… / socks5://…):",
                validate=lambda raw: _validate_field(raw=raw, ui=ui),
                shell=shell,
                ui=ui,
            )

            if not raw:
                continue

            services.settings.set_value(key="proxy", value=raw)
            services.runtime.invalidate_model()
            continue

        if choice == 1:
            services.settings.set_value(key="proxy", value="")
            services.runtime.invalidate_model()
            continue
