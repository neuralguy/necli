from __future__ import annotations

from necli.application.presets.service import AgentPresetService
from necli.interfaces.cli.commands.menus._editor import editor_command, open_in_editor
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete
from necli.core.models.workspace import AgentPreset
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def agents_interactive(*, service: AgentPresetService, shell: Shell, ui: UiDependencies) -> None:
    """Open the preset list and dispatch preset actions"""

    while True:
        presets = service.list()

        if not presets:
            choice = await card_menu(
                items=[{"label": "Create preset…", "action": True}],
                title="Agent presets",
                facts=[f"No agent presets yet · {service.repository.directory}"],
                shell=shell, ui=ui,
            )

            if choice == 0:
                await _preset_create_interactive(service=service, shell=shell, ui=ui)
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
            {
                "label": "Create preset…",
                "hint": str(service.repository.directory),
                "action": True,
            }
        )

        choice = await card_menu(
            items=items, title="Agent presets", facts=[f"{len(presets)} preset(s)"], shell=shell, ui=ui
        )

        if choice is None:
            return

        if choice == len(presets):
            await _preset_create_interactive(service=service, shell=shell, ui=ui)
            continue

        await _preset_detail_menu(preset=presets[choice], service=service, shell=shell, ui=ui)


async def _preset_detail_menu(
    preset: AgentPreset, *, service: AgentPresetService, shell: Shell, ui: UiDependencies
) -> None:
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
                "label": ui.localization.t(key="api.delete"),
                "hint": ui.localization.t(key="api.delete_permanent"),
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
            shell=shell, ui=ui,
        )

        if choice is None:
            return

        if choice == 0:
            preset_file = str(preset.path / "AGENT.md")
            await open_in_editor(path=preset_file)
            reloaded = service.load(name=preset.name)

            if reloaded is None:
                return

            preset = reloaded
            continue

        if choice == 1:
            if await confirm_delete(question=f"Delete preset '{preset.name}'?", shell=shell, ui=ui):
                service.remove(name=preset.name)
                return

            continue


async def _preset_create_interactive(*, service: AgentPresetService, shell: Shell, ui: UiDependencies) -> None:
    """Collect fields for a new preset and open it for editing"""
    name = await overlays.ask_text(label="Name:", shell=shell, ui=ui)

    if not name:
        return

    desc = await overlays.ask_text(label="Description:", shell=shell, ui=ui)

    if desc is None:
        return

    base = await overlays.ask_text(label="Base role (scout/implement/verify, default implement):", shell=shell, ui=ui)
    if base is None:
        return
    base = base.strip().lower() or "implement"
    if base not in {"scout", "implement", "verify"}:
        return

    model = await overlays.ask_text(label="Model (optional):", shell=shell, ui=ui)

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

    preset = service.create(
        name=name,
        description=description,
        body=body,
        model=model_name,
        **({"base": base} if base != "implement" else {}),
    )
    await open_in_editor(path=str(preset.path / "AGENT.md"))
