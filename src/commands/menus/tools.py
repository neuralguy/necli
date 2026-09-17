"""Enable and disable registered tools through an interactive command menu

Functions:
    _tool_description: Returns the localized description of a registered tool
    _tool_item: Builds one rendered menu item from registered tool metadata
    tools_interactive: Opens the tool list and applies enable or disable actions
"""

from commands.menus._style import card_menu, facts_line
from config.i18n import t as _
from tools.runtime.registry import list_tool_info, set_tool_enabled


def _tool_description(tool: dict[str, object]) -> str:
    """Return the localized description of a registered tool"""
    name = str(tool["name"])
    key = f"tools.description.{name}"
    description = _(key=key)

    if description == key:
        return str(tool["description"])

    return description


def _tool_item(tool: dict[str, object]) -> dict:
    """Build one rendered menu item from registered tool metadata"""
    enabled = bool(tool["enabled"])

    if enabled:
        icon = "●"
        style = "success"
        badge = _(key="tools.enabled")
    else:
        icon = "○"
        style = "muted"
        badge = _(key="tools.disabled")

    return {
        "icon": icon,
        "icon_style": style,
        "label": str(tool["name"]),
        "hint": _tool_description(tool=tool),
        "badge": badge,
        "badge_style": style,
    }


async def tools_interactive() -> None:
    """Open the tool list and apply enable or disable actions"""

    while True:
        tools = list_tool_info()
        choice = await card_menu(
            items=[_tool_item(tool=tool) for tool in tools],
            title=_(key="tools.title"),
            facts=[
                facts_line(
                    _(key="tools.hint"),
                    _(
                        key="tools.count",
                        enabled=sum(bool(t["enabled"]) for t in tools),
                        total=len(tools),
                    ),
                )
            ],
        )

        if choice is None:
            return

        tool = tools[choice]
        enabled = bool(tool["enabled"])

        if enabled:
            action_label = _(key="tools.disable")
            action_hint = _(key="tools.disable_hint")
            action_icon = "○"
            action_style = "warning"
            status = _(key="tools.enabled")
            status_style = "success"
        else:
            action_label = _(key="tools.enable")
            action_hint = _(key="tools.enable_hint")
            action_icon = "●"
            action_style = "success"
            status = _(key="tools.disabled")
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
            facts=[_tool_description(tool=tool)],
        )

        if action == 0:
            set_tool_enabled(tool_name=str(tool["name"]), enabled=not enabled)
