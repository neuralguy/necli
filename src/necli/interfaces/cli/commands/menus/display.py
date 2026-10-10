from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def _choose_mode(
    *, compact: bool, services: FrontendServices, shell: Shell, ui: UiDependencies
) -> None:
    """Open the multi-select block picker for one display mode"""
    tools = services.tools.list_tools()
    blocks = [str(tool["name"]) for tool in tools] + ["reasoning"]
    selected = ui.display.get_full_blocks(compact=compact)

    if "*" in selected:
        selected = set(blocks)

    checked = {index for index, name in enumerate(blocks) if name in selected}

    while True:
        if compact:
            title = ui.localization.t(key="display.compact")
        else:
            title = ui.localization.t(key="display.full")

        result = await card_menu(
            items=[{"label": name, "active": name in selected} for name in blocks]
            + [{"label": ui.localization.t(key="common.done")}],
            shell=shell,
            ui=ui,
            title=title,
            facts=[
                facts_line(
                    ui.localization.t(key="display.choose"), f"{len(selected)}/{len(blocks)}"
                )
            ],
            multi=True,
            checked=checked,
        )

        if result is None:
            return

        choice, checked = result

        if choice is None or choice == len(blocks):
            ui.display.set_full_blocks(
                compact=compact, blocks={blocks[index] for index in checked if index < len(blocks)}
            )
            return


async def patch_diff_interactive(
    *, services: FrontendServices, shell: Shell, ui: UiDependencies
) -> None:
    """Select inline or side-by-side patch rendering"""
    current = str(services.settings.get(key="diff.mode", default="inline"))
    choice = await card_menu(
        items=[
            {"label": ui.localization.t(key="display.diff_inline"), "active": current == "inline"},
            {
                "label": ui.localization.t(key="display.diff_side_by_side"),
                "active": current == "side_by_side",
            },
        ],
        shell=shell,
        ui=ui,
        title=ui.localization.t(key="display.patch_diff"),
    )

    if choice is not None and choice < 2:
        services.settings.set_value(key="diff.mode", value=("inline", "side_by_side")[choice])


async def full_blocks_interactive(
    *, services: FrontendServices, shell: Shell, ui: UiDependencies
) -> None:
    """Open compact and full block-display settings"""
    while True:
        compact_blocks = ui.display.get_full_blocks(compact=True)
        full_blocks = ui.display.get_full_blocks(compact=False)

        if "*" in compact_blocks:
            compact = "all"
        else:
            compact = str(len(compact_blocks))

        if "*" in full_blocks:
            full = "all"
        else:
            full = str(len(full_blocks))

        choice = await card_menu(
            items=[
                {
                    "label": ui.localization.t(key="display.compact"),
                    "hint": f"- {len(compact_blocks)}",
                },
                {"label": ui.localization.t(key="display.full"), "hint": f"- {len(full_blocks)}"},
            ],
            shell=shell,
            ui=ui,
            title=ui.localization.t(key="display.title"),
            facts=[
                facts_line(
                    ui.localization.t(key="display.compact"),
                    compact,
                    ui.localization.t(key="display.full"),
                    full,
                )
            ],
        )

        if choice is None:
            return

        await _choose_mode(compact=choice == 0, services=services, shell=shell, ui=ui)
