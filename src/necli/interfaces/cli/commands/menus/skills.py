from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from necli.application.skills.service import SkillService
from necli.interfaces.cli.commands.menus._editor import editor_command, open_in_editor
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete
from necli.core.models.skills import SkillInfo
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import ask_text

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def _skill_detail_menu(skill: SkillInfo, *, service: SkillService, ui: UiDependencies, shell: Shell) -> None:
    """Open enablement, editing, and deletion actions for one skill"""
    cursor = 0

    while True:
        active = service.is_active(name=skill.name)
        body_lines = [
            line for line in skill.body[:400].splitlines() if line.strip()
        ][:6]

        if active:
            toggle_label = ui.localization.t(key="skills.toggle_disable")
            toggle_hint = ui.localization.t(key="skills.toggle_hint_off")
            toggle_icon = ui.settings.get(key="menu_icons.disabled")
            toggle_style = "warning"
            status = ui.localization.t(key="skills.active")
            status_style = "success"
        else:
            toggle_label = ui.localization.t(key="skills.toggle_enable")
            toggle_hint = ui.localization.t(key="skills.toggle_hint_on")
            toggle_icon = ui.settings.get(key="menu_icons.enabled")
            toggle_style = "success"
            status = ui.localization.t(key="skills.inactive")
            status_style = "muted"

        actions = [
            {
                "label": toggle_label,
                "hint": toggle_hint,
                "icon": toggle_icon,
                "icon_style": toggle_style,
                "action": "toggle",
            }
        ]

        if service.is_user(skill=skill):
            actions.extend(
                [
                    {
                        "label": ui.localization.t(key="skills.edit"),
                        "hint": editor_command(),
                        "icon": ui.settings.get(key="menu_icons.edit"),
                        "icon_style": "dim",
                        "action": "edit",
                    },
                    {
                        "label": ui.localization.t(key="api.delete"),
                        "hint": ui.localization.t(key="api.delete_permanent"),
                        "icon": ui.settings.get(key="menu_icons.deny"),
                        "icon_style": "error",
                        "action": "delete",
                    },
                ]
            )

        if skill.description:
            description = skill.description
        else:
            description = ui.localization.t(key="skills.no_description")

        choice = await card_menu(
            current=cursor,
            items=actions,
            title=skill.name,
            status=status,
            status_style=status_style,
            facts=[
                description,
                str(skill.path / "SKILL.md"),
                *body_lines,
            ],
            ui=ui,
            shell=shell,
        )

        if choice is None:
            return

        cursor = choice
        action = actions[choice]["action"]

        if action == "toggle":
            if active:
                service.deactivate(name=skill.name)
            else:
                service.activate(name=skill.name)

            return

        if action == "edit":
            await open_in_editor(path=str(skill.path / "SKILL.md"))
            reloaded = service.load(name=skill.name)

            if reloaded is None:
                return

            skill = reloaded
            continue

        if await confirm_delete(
            question=ui.localization.t(key="skills.delete_q", name=skill.name),
            ui=ui, shell=shell,
        ):
            service.remove(name=skill.name)
            return


async def _skill_create_interactive(*, service: SkillService, ui: UiDependencies, shell: Shell) -> None:
    """Collect fields for a new user skill and open it for editing"""
    name = await ask_text(label=f"{ui.localization.t(key='skills.field_name')}:", shell=shell, ui=ui)

    if not name:
        return

    description = await ask_text(
        label=f"{ui.localization.t(key='skills.field_description')}:", shell=shell, ui=ui
    )

    if description is None:
        return

    if not description:
        description = name

    skill = service.create(
        name=name,
        description=description,
        body=f"# {name}\n\nSkill instructions here",
    )
    await open_in_editor(path=str(skill.path / "SKILL.md"))


async def skills_interactive(*, service: SkillService, ui: UiDependencies, shell: Shell) -> None:
    """Open the skill list and create action"""
    cursor = 0
    user_directory = service.user_directory.expanduser().resolve()

    while True:
        skills = [
            summary for summary in service.list()
            if Path(summary.path).parent.resolve() == user_directory
        ]

        if not skills:
            choice = await card_menu(
                items=[{"label": ui.localization.t(key="skills.create"), "action": True}],
                title=ui.localization.t(key="skills.title"),
                framed=True,
                facts=[ui.localization.t(key="skills.no_skills", dir=service.user_directory)],
                ui=ui, shell=shell,
            )

            if choice == 0:
                await _skill_create_interactive(service=service, ui=ui, shell=shell)
                continue

            return

        active_count = 0
        items: list[dict] = []

        for summary in skills:
            active = service.is_active(name=summary.name)

            if active:
                active_count += 1
                icon = ui.settings.get(key="menu_icons.enabled")
                icon_style = "success"
                badge = ui.localization.t(key="skills.active")
            else:
                icon = ui.settings.get(key="menu_icons.disabled")
                icon_style = "muted"
                badge = ui.localization.t(key="skills.inactive")

            if summary.description:
                hint = summary.description
            else:
                hint = "—"

            items.append(
                {
                    "icon": icon,
                    "icon_style": icon_style,
                    "label": summary.name,
                    "hint": hint,
                    "badge": badge,
                    "badge_style": icon_style,
                }
            )

        items.append({"separator": True})
        items.append(
            {
                "label": ui.localization.t(key="skills.create"),
                "hint": str(service.user_directory),
                "action": True,
            }
        )
        choice = await card_menu(
            current=cursor,
            items=items,
            title=ui.localization.t(key="skills.title"),
            catalog=True,
            catalog_padding=24,
            facts=[f"{len(skills)}{ui.settings.get(key='symbols.separator')}{active_count} {ui.localization.t(key='skills.active')}"],
            ui=ui, shell=shell,
        )

        if choice is None:
            return

        cursor = choice

        if choice == len(skills) + 1:
            await _skill_create_interactive(service=service, ui=ui, shell=shell)
            continue

        loaded = service.load(name=skills[choice].name)

        if loaded is None:
            return

        await _skill_detail_menu(skill=loaded, service=service, ui=ui, shell=shell)
