"""Manage reusable subagent presets through interactive command menus

Functions:
    agents_interactive: Opens the preset list and dispatches preset actions
    _preset_detail_menu: Opens actions for one existing preset
    _preset_create_interactive: Collects fields for a new preset and opens it for editing
"""

from agent.agent_presets import (
    create_preset,
    get_agents_dir,
    list_presets,
    load_preset,
    remove_preset,
)
from commands.menus._editor import editor_command, open_in_editor
from commands.menus._style import card_menu, confirm_delete
from config.i18n import t as _
from ui import overlays


async def agents_interactive() -> None:
    """Open the preset list and dispatch preset actions"""

    while True:
        presets = list_presets()

        if not presets:
            choice = await card_menu(
                items=[{"label": "Create preset…", "action": True}],
                title="Agent presets",
                facts=[f"No agent presets yet · {get_agents_dir()}"],
            )

            if choice == 0:
                await _preset_create_interactive()
                continue

            return

        items = [
            {
                "label": p.name,
                "hint": p.description or "—",
                "badge": p.model or "",
                "badge_style": "accent",
            }
            for p in presets
        ]
        items.append(
            {"label": "Create preset…", "hint": str(get_agents_dir()), "action": True}
        )

        choice = await card_menu(
            items=items, title="Agent presets", facts=[f"{len(presets)} preset(s)"]
        )

        if choice is None:
            return

        if choice == len(presets):
            await _preset_create_interactive()
            continue

        await _preset_detail_menu(preset=presets[choice])


async def _preset_detail_menu(preset):
    """Open actions for one existing preset"""

    while True:
        body_lines = [ln for ln in preset.body[:400].splitlines() if ln.strip()][:6]
        actions = [
            {
                "label": "Edit",
                "hint": editor_command(),
                "icon": "✎",
                "icon_style": "dim",
                "action": True,
            },
            {
                "label": _(key="api.delete"),
                "hint": _(key="api.delete_permanent"),
                "icon": "✗",
                "icon_style": "error",
                "action": True,
            },
        ]
        choice = await card_menu(
            items=actions,
            title=preset.name,
            status=preset.model or "",
            status_style="accent",
            facts=[
                preset.description or "—",
                str(preset.path / "AGENT.md"),
                *body_lines,
            ],
        )

        if choice is None:
            return

        if choice == 0:
            preset_file = str(preset.path / "AGENT.md")
            await open_in_editor(path=preset_file)
            reloaded = load_preset(name=preset.name)

            if reloaded is None:
                return

            preset = reloaded
            continue

        if choice == 1:
            if await confirm_delete(question=f"Delete preset '{preset.name}'?"):
                remove_preset(name=preset.name)
                return

            continue


async def _preset_create_interactive() -> None:
    """Collect fields for a new preset and open it for editing"""
    name = await overlays.ask_text(label="Name:")

    if not name:
        return

    desc = await overlays.ask_text(label="Description:")

    if desc is None:
        return

    model = await overlays.ask_text(label="Model (optional):")

    if model is None:
        return

    body = f"You are the {name} subagent.\n\nDescribe the instructions here"

    if desc:
        description = desc
    else:
        description = name

    if model:
        model_name = model
    else:
        model_name = None

    preset = create_preset(
        name=name,
        description=description,
        body=body,
        model=model_name,
    )
    await open_in_editor(path=str(preset.path / "AGENT.md"))
