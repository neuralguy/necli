from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.notifications import DesktopNotifications

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def notifications_interactive(
    *,
    services: FrontendServices,
    ui: UiDependencies,
    shell: Shell,
    notifications: DesktopNotifications,
) -> None:
    """Choose notification preference and preview the enabled setting."""
    enabled = bool(services.settings.get(key="notifications_enabled", default=True))
    items = [
        {"label": ui.localization.t(key="notifications.on"), "active": enabled},
        {"label": ui.localization.t(key="notifications.off"), "active": not enabled},
    ]
    choice = await card_menu(
        items=items,
        title=ui.localization.t(key="notifications.title"),
        current=int(not enabled),
        shell=shell,
        ui=ui,
    )
    if choice is None:
        return

    services.settings.set_value(key="notifications_enabled", value=choice == 0)
    if choice == 0:
        notifications.notify_test()
