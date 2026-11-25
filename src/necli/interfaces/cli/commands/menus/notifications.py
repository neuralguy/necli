from __future__ import annotations

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.ui.notifications import DesktopNotifications


def toggle_notifications(*, services: FrontendServices, notifications: DesktopNotifications) -> None:
    """Toggle desktop notifications and preview the enabled setting"""
    enabled = not services.settings.get(key="notifications_enabled", default=True)
    services.settings.set_value(key="notifications_enabled", value=enabled)

    if enabled:
        notifications.notify_test()
