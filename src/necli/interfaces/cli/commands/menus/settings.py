from __future__ import annotations

from collections.abc import Awaitable, Callable

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.commands.menus.display import full_blocks_interactive, toggle_patch_diff
from necli.interfaces.cli.commands.menus.helpers import helpers_interactive
from necli.interfaces.cli.commands.menus.keybinds import keybinds_interactive
from necli.interfaces.cli.commands.menus.lang import lang_interactive
from necli.interfaces.cli.commands.menus.lsp import lsp_interactive
from necli.interfaces.cli.commands.menus.mcp import mcp_interactive
from necli.interfaces.cli.commands.menus.notifications import toggle_notifications
from necli.interfaces.cli.commands.menus.params import params_interactive
from necli.interfaces.cli.commands.menus.prompt import prompt_interactive
from necli.interfaces.cli.commands.menus.statusline import statusline_interactive
from necli.interfaces.cli.commands.menus.themes import themes_interactive
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.notifications import DesktopNotifications
from necli.interfaces.cli.ui.shell import Shell


async def _open_action(
    action: str,
    *,
    services: FrontendServices,
    ui: UiDependencies,
    shell: Shell,
    user_prompts: UserPromptRepository,
    notifications: DesktopNotifications,
    open_insights: Callable[[], Awaitable[None]],
) -> None:
    """Open one directly selected configuration section"""
    if action == "prompts":
        await prompt_interactive(services=services, user_prompts=user_prompts, ui=ui, shell=shell)
    elif action == "insights_reports":
        await open_insights()
    elif action == "helpers":
        await helpers_interactive(services=services, ui=ui, shell=shell)
    elif action == "params":
        await params_interactive(services=services, ui=ui, shell=shell)
    elif action == "lsp":
        await lsp_interactive(service=services.integrations, ui=ui, shell=shell)
    elif action == "mcp":
        await mcp_interactive(service=services.integrations, ui=ui, shell=shell)
    elif action == "lang":
        await lang_interactive(services=services, ui=ui, shell=shell)
    elif action == "notifications":
        toggle_notifications(services=services, notifications=notifications)
    elif action == "display_blocks":
        await full_blocks_interactive(services=services, ui=ui, shell=shell)
    elif action == "patch_diff":
        toggle_patch_diff(services=services)
    elif action == "themes":
        await themes_interactive(services=services, ui=ui, shell=shell)
    elif action == "statusline":
        await statusline_interactive(services=services, ui=ui, shell=shell)
    elif action == "keybinds":
        await keybinds_interactive(services=services, ui=ui, shell=shell)
    else:
        raise ValueError(f"Unknown configuration section: {action}")


async def settings_interactive(
    *,
    action: str,
    services: FrontendServices,
    ui: UiDependencies,
    shell: Shell,
    user_prompts: UserPromptRepository,
    notifications: DesktopNotifications,
    open_insights: Callable[[], Awaitable[None]],
) -> None:
    """Dispatch standalone configuration commands and the interface menu"""
    if action != "ui":
        await _open_action(
            action=action, services=services, ui=ui, shell=shell,
            user_prompts=user_prompts, notifications=notifications,
            open_insights=open_insights,
        )
        return

    entries = (
        ("themes", "themes.title", "help.themes"),
        ("notifications", "notifications.title", "help.notifications"),
        ("display_blocks", "display.title", "display.hint"),
        ("patch_diff", "display.patch_diff", "display.patch_diff_hint"),
        ("keybinds", "keybinds.title", "help.keybinds"),
    )

    cursor = 0

    while True:
        if services.settings.get(key="notifications_enabled", default=True):
            notifications_label = "notifications.on"
        else:
            notifications_label = "notifications.off"

        if services.settings.get(key="diff.mode", default="inline") == "inline":
            diff_label = "display.diff_inline"
        else:
            diff_label = "display.diff_side_by_side"

        items = [
            {"label": ui.localization.t(key=label), "hint": ui.localization.t(key=hint)}
            for _, label, hint in entries
        ]
        items[1]["badge"] = ui.localization.t(key=notifications_label)
        items[3]["badge"] = ui.localization.t(key=diff_label)
        choice = await card_menu(
            current=cursor,
            items=items,
            title=ui.localization.t(key="ui.title"), shell=shell, ui=ui,
            framed=True,
        )

        if choice is None:
            return

        cursor = choice
        await _open_action(
            action=entries[choice][0], services=services, ui=ui, shell=shell,
            user_prompts=user_prompts, notifications=notifications,
            open_insights=open_insights,
        )
