from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _tool_description(tool: dict[str, object], *, ui: UiDependencies) -> str:
    """Return the localized description of a registered tool"""
    name = str(tool["name"])
    key = f"tools.description.{name}"
    description = ui.localization.t(key=key)

    if description == key:
        return str(tool["description"])

    return description


def _tool_item(tool: dict[str, object], *, ui: UiDependencies) -> dict:
    """Build one rendered menu item from registered tool metadata"""
    enabled = bool(tool["enabled"])

    if enabled:
        icon = ui.settings.get(key="menu_icons.enabled")
        style = "success"
        badge = ui.localization.t(key="tools.enabled")
    else:
        icon = ui.settings.get(key="menu_icons.disabled")
        style = "muted"
        badge = ui.localization.t(key="tools.disabled")

    return {
        "icon": icon,
        "icon_style": style,
        "label": str(tool["name"]),
        "hint": _tool_description(tool=tool, ui=ui),
        "badge": badge,
        "badge_style": style,
    }


async def tools_interactive(*, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Open the tool list and apply enable or disable actions"""
    cursor = 0

    while True:
        tools = services.tools.list_tools()
        choice = await card_menu(
            current=cursor,
            items=[_tool_item(tool=tool, ui=ui) for tool in tools],
            shell=shell,
            ui=ui,
            title=ui.localization.t(key="tools.title"),
            catalog=True,
            facts=[
                facts_line(
                    ui.localization.t(key="tools.hint"),
                    ui.localization.t(
                        key="tools.count",
                        enabled=sum(bool(t["enabled"]) for t in tools),
                        total=len(tools),
                    ),
                    ui=ui,
                )
            ],
        )

        if choice is None:
            return

        cursor = choice
        tool = tools[choice]
        enabled = bool(tool["enabled"])

        if enabled:
            action_label = ui.localization.t(key="tools.disable")
            action_hint = ui.localization.t(key="tools.disable_hint")
            action_icon = ui.settings.get(key="menu_icons.disabled")
            action_style = "warning"
            status = ui.localization.t(key="tools.enabled")
            status_style = "success"
        else:
            action_label = ui.localization.t(key="tools.enable")
            action_hint = ui.localization.t(key="tools.enable_hint")
            action_icon = ui.settings.get(key="menu_icons.enabled")
            action_style = "success"
            status = ui.localization.t(key="tools.disabled")
            status_style = "muted"

        action = await card_menu(
            items=[
                {
                    "label": action_label,
                    "hint": action_hint,
                    "icon": action_icon,
                    "icon_style": action_style,
                    "action": True,
                },
            ],
            title=str(tool["name"]),
            status=status,
            status_style=status_style,
            shell=shell,
            ui=ui,
            facts=[_tool_description(tool=tool, ui=ui)],
        )

        if action == 0:
            services.tools.set_enabled(name=str(tool["name"]), enabled=not enabled)
