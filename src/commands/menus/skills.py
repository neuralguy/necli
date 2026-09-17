"""Manage discovered and user-defined skills through interactive command menus

Functions:
    _skill_detail_menu: Opens enablement, editing, and deletion actions for one skill
    _skill_create_interactive: Collects fields for a new user skill and opens it for editing
    skills_interactive: Opens the skill list and create action
"""

from commands.menus._editor import editor_command, open_in_editor
from commands.menus._style import card_menu, confirm_delete
from config.i18n import t as tr
from config.paths import USER_SKILLS_DIR
from skills import (
    activate_skill,
    create_skill,
    deactivate_skill,
    discover_skills,
    is_skill_active,
    is_user_skill,
    load_skill,
    remove_skill,
)
from skills.manager import SkillInfo
from ui import overlays


async def _skill_detail_menu(skill: SkillInfo) -> None:
    """Open enablement, editing, and deletion actions for one skill"""

    while True:
        active = is_skill_active(name=skill.name)
        body_lines = [
            line for line in skill.body[:400].splitlines() if line.strip()
        ][:6]

        if active:
            toggle_label = tr(key="skills.toggle_disable")
            toggle_hint = tr(key="skills.toggle_hint_off")
            toggle_icon = "○"
            toggle_style = "warning"
            status = tr(key="skills.active")
            status_style = "success"
        else:
            toggle_label = tr(key="skills.toggle_enable")
            toggle_hint = tr(key="skills.toggle_hint_on")
            toggle_icon = "●"
            toggle_style = "success"
            status = tr(key="skills.inactive")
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

        if is_user_skill(skill=skill):
            actions.extend(
                [
                    {
                        "label": tr(key="skills.edit"),
                        "hint": editor_command(),
                        "icon": "✎",
                        "icon_style": "dim",
                        "action": "edit",
                    },
                    {
                        "label": tr(key="api.delete"),
                        "hint": tr(key="api.delete_permanent"),
                        "icon": "✗",
                        "icon_style": "error",
                        "action": "delete",
                    },
                ]
            )

        if skill.description:
            description = skill.description
        else:
            description = tr(key="skills.no_description")

        choice = await card_menu(
            items=actions,
            title=skill.name,
            status=status,
            status_style=status_style,
            facts=[
                description,
                str(skill.path / "SKILL.md"),
                *body_lines,
            ],
        )

        if choice is None:
            return

        action = actions[choice]["action"]

        if action == "toggle":
            if active:
                deactivate_skill(name=skill.name)
            else:
                activate_skill(name=skill.name)

            return

        if action == "edit":
            await open_in_editor(path=str(skill.path / "SKILL.md"))
            reloaded = load_skill(name=skill.name)

            if reloaded is None:
                return

            skill = reloaded
            continue

        if await confirm_delete(question=tr(key="skills.delete_q", name=skill.name)):
            remove_skill(name=skill.name)
            return


async def _skill_create_interactive() -> None:
    """Collect fields for a new user skill and open it for editing"""
    name = await overlays.ask_text(label=f"{tr(key='skills.field_name')}:")

    if not name:
        return

    description = await overlays.ask_text(
        label=f"{tr(key='skills.field_description')}:"
    )

    if description is None:
        return

    if not description:
        description = name

    skill = create_skill(
        name=name,
        description=description,
        content=f"# {name}\n\nSkill instructions here",
    )
    await open_in_editor(path=str(skill.path / "SKILL.md"))


async def skills_interactive() -> None:
    """Open the skill list and create action"""

    while True:
        skills = discover_skills()

        if not skills:
            choice = await card_menu(
                items=[{"label": tr(key="skills.create"), "action": True}],
                title=tr(key="skills.title"),
                facts=[tr(key="skills.no_skills", dir=USER_SKILLS_DIR)],
            )

            if choice == 0:
                await _skill_create_interactive()
                continue

            return

        active_count = 0
        items: list[dict] = []

        for skill in skills:
            active = is_skill_active(name=skill.name)

            if active:
                active_count += 1
                icon = "●"
                icon_style = "success"
                badge = tr(key="skills.active")
            else:
                icon = "·"
                icon_style = "dim"
                badge = ""

            if skill.description:
                hint = skill.description
            else:
                hint = "—"

            items.append(
                {
                    "icon": icon,
                    "icon_style": icon_style,
                    "label": skill.name,
                    "hint": hint,
                    "badge": badge,
                    "badge_style": "success",
                }
            )

        items.append(
            {
                "label": tr(key="skills.create"),
                "hint": str(USER_SKILLS_DIR),
                "action": True,
            }
        )
        choice = await card_menu(
            items=items,
            title=tr(key="skills.title"),
            facts=[f"{len(skills)} · {active_count} {tr(key='skills.active')}"],
        )

        if choice is None:
            return

        if choice == len(skills):
            await _skill_create_interactive()
            continue

        await _skill_detail_menu(skill=skills[choice])