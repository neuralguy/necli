"""Toggle desktop notifications through the settings command menu

Functions:
    notifications_interactive: Opens the notification toggle and applies the selected state
"""

from commands.menus._style import card_menu
from config.i18n import t
from config.settings import get as config_get
from config.settings import set_value as config_set
from ui.notifications import notify_test


async def notifications_interactive() -> None:
    """Open the notification toggle and apply the selected state"""
    enabled = bool(config_get(key="notifications_enabled", default=True))
    items = [
        {"label": t(key="notifications.on"), "active": enabled},
        {"label": t(key="notifications.off"), "active": not enabled},
    ]

    choice = await card_menu(
        items=items,
        title=t(key="notifications.title"),
        current=int(not enabled),
    )

    if choice is None:
        return

    config_set(key="notifications_enabled", value=choice == 0)

    if choice == 0:
        notify_test()
