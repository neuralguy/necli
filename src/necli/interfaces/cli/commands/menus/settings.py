from __future__ import annotations

from collections.abc import Awaitable, Callable

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.commands.menus.display import full_blocks_interactive, patch_diff_interactive
from necli.interfaces.cli.commands.menus.helpers import helpers_interactive
from necli.interfaces.cli.commands.menus.lang import lang_interactive
from necli.interfaces.cli.commands.menus.lsp import lsp_interactive
from necli.interfaces.cli.commands.menus.mcp import mcp_interactive
from necli.interfaces.cli.commands.menus.notifications import notifications_interactive
from necli.interfaces.cli.commands.menus.params import params_interactive
from necli.interfaces.cli.commands.menus.prompt import prompt_interactive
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
    open_memory: Callable[[], Awaitable[None]],
    open_insights: Callable[[], Awaitable[None]],
) -> None:
    """Open one directly selected configuration section"""
    if action == "prompts":
        await prompt_interactive(services=services, user_prompts=user_prompts, ui=ui, shell=shell)
    elif action == "memory":
        await open_memory()
    elif action == "insights_reports":
        await open_insights()
    elif action == "helpers":
        await helpers_interactive(services=services, ui=ui, shell=shell)
    elif action == "params":
        await params_interactive(services=services, ui=ui, shell=shell)
    elif action == "lsp":
        await lsp_interactive(service=services.integrations, services=services, ui=ui, shell=shell)
    elif action == "mcp":
        await mcp_interactive(service=services.integrations, ui=ui, shell=shell)
    elif action == "lang":
        await lang_interactive(services=services, ui=ui, shell=shell)
    elif action == "notifications":
        await notifications_interactive(services=services, ui=ui, shell=shell, notifications=notifications)
    elif action == "display_blocks":
        await full_blocks_interactive(services=services, ui=ui, shell=shell)
    elif action == "patch_diff":
        await patch_diff_interactive(services=services, ui=ui, shell=shell)
    elif action == "themes":
        await themes_interactive(services=services, ui=ui, shell=shell)
    elif action == "poke":
        choice = await card_menu(
            items=[{"label": ui.localization.t(key="display.ui_group.mascot"),
                    "active": bool(ui.settings.get(key="mascot.enabled"))}],
            title=ui.localization.t(key="display.ui_group.mascot"), shell=shell, ui=ui,
        )

        if choice is not None:
            ui.settings.set_value(key="mascot.enabled", value=not ui.settings.get(key="mascot.enabled"))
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
    open_memory: Callable[[], Awaitable[None]],
    open_insights: Callable[[], Awaitable[None]],
) -> None:
    """Dispatch standalone configuration commands and the interface menu"""
    if action != "ui":
        await _open_action(
            action=action, services=services, ui=ui, shell=shell,
            user_prompts=user_prompts, notifications=notifications,
            open_memory=open_memory, open_insights=open_insights,
        )
        return

    entries = (
        ("themes", "themes.title", "help.themes"),
        ("notifications", "notifications.title", "help.notifications"),
        ("display_blocks", "display.title", "display.hint"),
        ("patch_diff", "display.patch_diff", "display.patch_diff_hint"),
    )

    cursor = 0

    while True:
        choice = await card_menu(
            current=cursor,
            items=[
                {"label": ui.localization.t(key=label), "hint": ui.localization.t(key=hint)}
                for _, label, hint in entries
            ],
            title=ui.localization.t(key="ui.title"), shell=shell, ui=ui,
            framed=True,
        )

        if choice is None:
            return

        cursor = choice
        await _open_action(
            action=entries[choice][0], services=services, ui=ui, shell=shell,
            user_prompts=user_prompts, notifications=notifications,
            open_memory=open_memory, open_insights=open_insights,
        )
