from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def _choose_mode(*, compact: bool, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Toggle and persist individual blocks for one display mode"""
    tools = services.tools.list_tools()
    blocks = [str(tool["name"]) for tool in tools] + ["reasoning"]
    selected = ui.display.get_full_blocks(compact=compact)

    if "*" in selected:
        selected = set(blocks)

    cursor = 0

    while True:
        if compact:
            title = ui.localization.t(key="display.compact")
        else:
            title = ui.localization.t(key="display.full")

        items = []

        for name in blocks:
            marker = "menu_icons.disabled"

            if name in selected:
                marker = "menu_icons.enabled"

            items.append({"label": name, "badge": ui.settings.get(key=marker)})

        choice = await card_menu(
            current=cursor,
            items=[*items, {"label": ui.localization.t(key="common.done")}],
            shell=shell,
            ui=ui,
            title=title,
            facts=[facts_line(ui.localization.t(key="display.choose"), f"{len(selected)}/{len(blocks)}", ui=ui)],
            framed=True,
        )

        if choice is None or choice == len(blocks):
            return

        cursor = choice

        if blocks[choice] in selected:
            selected.remove(blocks[choice])
        else:
            selected.add(blocks[choice])

        ui.display.set_full_blocks(compact=compact, blocks=selected)


def toggle_patch_diff(*, services: FrontendServices) -> None:
    """Toggle inline and side-by-side patch rendering"""

    if services.settings.get(key="diff.mode", default="inline") == "inline":
        mode = "side_by_side"
    else:
        mode = "inline"

    services.settings.set_value(key="diff.mode", value=mode)


async def full_blocks_interactive(*, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Open compact and full block-display settings"""
    cursor = 0

    while True:
        compact_blocks = ui.display.get_full_blocks(compact=True)
        full_blocks = ui.display.get_full_blocks(compact=False)

        if "*" in compact_blocks:
            compact = ui.localization.t(key="display.all")
        else:
            compact = str(len(compact_blocks))

        if "*" in full_blocks:
            full = ui.localization.t(key="display.all")
        else:
            full = str(len(full_blocks))

        choice = await card_menu(
            current=cursor,
            items=[
                {"label": ui.localization.t(key="display.compact"), "badge": compact},
                {"label": ui.localization.t(key="display.full"), "badge": full},
            ],
            shell=shell,
            ui=ui,
            title=ui.localization.t(key="display.title"),
            framed=True,
        )

        if choice is None:
            return

        cursor = choice
        await _choose_mode(compact=choice == 0, services=services, shell=shell, ui=ui)
