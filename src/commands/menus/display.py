"""Configure expanded tool blocks and patch diff rendering

Constants:
    _REASONING_BLOCKS: Lists reasoning block names excluded from registered tool discovery

Functions:
    _choose_mode: Opens the multi-select block picker for one display mode
    patch_diff_interactive: Selects inline or side-by-side patch rendering
    full_blocks_interactive: Opens compact and full block-display settings
"""

from __future__ import annotations

from commands.menus._style import card_menu, facts_line
from config.display import get_full_blocks, set_full_blocks
from config.i18n import t as tr
from config.ui import ui
from tools.runtime.registry import list_tools

_REASONING_BLOCKS = ("reasoning",)


async def _choose_mode(*, compact: bool) -> None:
    """Open the multi-select block picker for one display mode"""
    tools = [name for name in list_tools() if name not in _REASONING_BLOCKS]
    blocks = tools + list(_REASONING_BLOCKS)
    selected = get_full_blocks(compact=compact)

    if "*" in selected:
        selected = set(blocks)

    checked = {index for index, name in enumerate(blocks) if name in selected}

    while True:
        if compact:
            title = tr(key="display.compact")
        else:
            title = tr(key="display.full")

        result = await card_menu(
            items=[
                {"label": name, "active": name in selected}
                for name in blocks
            ]
            + [{"label": tr(key="common.done")}],
            title=title,
            facts=[
                facts_line(
                    tr(key="display.choose"),
                    f"{len(selected)}/{len(blocks)}",
                )
            ],
            multi=True,
            checked=checked,
        )

        if result is None:
            return

        choice, checked = result

        if choice is None or choice == len(blocks):
            set_full_blocks(
                compact=compact,
                blocks={blocks[index] for index in checked if index < len(blocks)},
            )
            return


async def patch_diff_interactive() -> None:
    """Select inline or side-by-side patch rendering"""
    current = str(ui.get(path="diff.mode", default="inline"))
    choice = await card_menu(
        items=[
            {"label": tr(key="display.diff_inline"), "active": current == "inline"},
            {
                "label": tr(key="display.diff_side_by_side"),
                "active": current == "side_by_side",
            },
        ],
        title=tr(key="display.patch_diff"),
    )

    if choice is not None and choice < 2:
        ui.set(path="diff.mode", value=("inline", "side_by_side")[choice])


async def full_blocks_interactive() -> None:
    """Open compact and full block-display settings"""

    while True:
        compact_blocks = get_full_blocks(compact=True)
        full_blocks = get_full_blocks(compact=False)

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
                    "label": tr(key="display.compact"),
                    "hint": f"- {len(compact_blocks)}",
                },
                {
                    "label": tr(key="display.full"),
                    "hint": f"- {len(full_blocks)}",
                },
            ],
            title=tr(key="display.title"),
            facts=[
                facts_line(
                    tr(key="display.compact"),
                    compact,
                    tr(key="display.full"),
                    full,
                )
            ],
        )

        if choice is None:
            return

        await _choose_mode(compact=choice == 0)