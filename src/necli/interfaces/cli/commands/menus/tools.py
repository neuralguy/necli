from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import CardMenu, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width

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


class ToolsMenu(CardMenu):
    """Keep the tool catalog open while updating the selected tool"""

    def __init__(self, *, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
        """Initialize the catalog from the current tool states"""
        self.services = services
        self.tools = services.tools.list_tools(configurable_only=True)
        self.revision = 0
        super().__init__(
            items=[_tool_item(tool=tool, ui=ui) for tool in self.tools],
            shell=shell,
            ui=ui,
            title=ui.localization.t(key="tools.title"),
            catalog=True,
        )
        self._update_facts()

    def _catalog_sizing_items(self) -> list[dict]:
        """Size the catalog for the widest value in each column"""
        return [{
            key: max((str(item.get(key, "")) for item in self._all_items), key=lambda value: cell_width(s=value), default="")
            for key in ("icon", "label", "hint", "badge")
        }]

    def _update_facts(self) -> None:
        """Refresh the tool count displayed by the catalog"""
        self.facts = [facts_line(
            self.ui.localization.t(key="tools.hint"),
            self.ui.localization.t(key="tools.count", enabled=sum(bool(tool["enabled"]) for tool in self.tools), total=len(self.tools)),
            ui=self.ui,
        )]

    def version(self) -> tuple:
        """Include tool state changes in the overlay render cache key"""
        return (*super().version(), self.revision)

    def handle_key(self, key: str, event) -> bool:
        """Toggle the selected tool without closing the overlay"""
        if key == "enter":
            if self.items and not self._is_skipped(idx=self.selected):
                index = self._original_index()
                tool = self.tools[index]
                self.services.tools.set_enabled(name=str(tool["name"]), enabled=not bool(tool["enabled"]))
                self.tools = self.services.tools.list_tools(configurable_only=True)
                item = _tool_item(tool=self.tools[index], ui=self.ui)
                self._all_items[index] = item
                self._search_values[index] = self._haystack(item=item)
                self.items[self.selected] = item
                self._widths.clear()
                self._update_facts()
                self.revision += 1

            return True

        return super().handle_key(key=key, event=event)


async def tools_interactive(*, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Open the tool catalog until the user dismisses it"""
    await shell.run_overlay(overlay=ToolsMenu(services=services, shell=shell, ui=ui))
