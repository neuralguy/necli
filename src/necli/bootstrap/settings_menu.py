from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.frontend_settings import PermissionSettings
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.cli.commands.menus.settings import settings_interactive
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.notifications import DesktopNotifications

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def bind_settings_menu(
    *,
    services: FrontendServices,
    ui: UiDependencies,
    shell: Shell,
    user_prompts: UserPromptRepository,
    permissions: PermissionSettings,
    notifications: DesktopNotifications,
    open_memory: Callable[[], Awaitable[None]],
    open_insights: Callable[[], Awaitable[None]],
) -> Callable[[], Awaitable[None]]:
    """Return a no-argument slash handler bound to this terminal's collaborators."""

    async def open_menu() -> None:
        await settings_interactive(
            services=services,
            ui=ui,
            shell=shell,
            user_prompts=user_prompts,
            permissions=permissions,
            notifications=notifications,
            open_memory=open_memory,
            open_insights=open_insights,
        )

    return open_menu
