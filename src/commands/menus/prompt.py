"""Manage saved user role prompts from the interactive settings menu

Functions:
    _prompt_name_error - Validates a new prompt name for inline input feedback
    _prompt_item - Builds one menu row for a saved prompt
    _prompt_action - Opens selection, editing, and deletion actions for one prompt
    _create_prompt_interactive - Creates and opens a named prompt
    prompt_interactive - Opens prompt enablement and saved prompt management
"""

from __future__ import annotations

from commands.menus._editor import open_in_editor
from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from config.settings import get, set_value
from prompts.user import (
    UserPrompt,
    create_user_prompt,
    delete_user_prompt,
    list_user_prompts,
    select_user_prompt,
)
from ui import overlays
from ui.text_layout import clip_visible


def _prompt_name_error(name: str) -> str | None:
    """Validate a new prompt name for inline input feedback"""
    normalized = name.strip()

    if (
        not normalized
        or normalized in {".", ".."}
        or any(character in normalized for character in ("/", "\\", "\x00", "\n", "\r"))
    ):
        return tr(key="prompt.name_invalid")

    if any(prompt.name == normalized for prompt in list_user_prompts()):
        return tr(key="prompt.name_exists")

    return None


def _prompt_item(prompt: UserPrompt, active_name: str) -> dict:
    """Build one menu row for a saved prompt"""
    lines = prompt.text.splitlines()

    if lines:
        hint = clip_visible(s=lines[0], width=100)
    else:
        hint = tr(key="prompt.empty")

    if prompt.name == active_name:
        icon = "●"
        icon_style = "success"
        badge = tr(key="prompt.active")
    else:
        icon = "·"
        icon_style = "dim"
        badge = ""

    return {
        "icon": icon,
        "icon_style": icon_style,
        "label": prompt.name,
        "hint": hint,
        "badge": badge,
        "badge_style": "success",
    }


async def _prompt_action(prompt: UserPrompt, active_name: str) -> None:
    """Open selection, editing, and deletion actions for one prompt"""
    preview = prompt.text.splitlines()[:5]

    if not preview:
        preview = [tr(key="prompt.empty")]

    while True:
        items = []

        if prompt.name != active_name:
            items.append(
                {
                    "label": tr(key="prompt.select"),
                    "hint": tr(key="prompt.select_hint"),
                    "action": True,
                }
            )

        items.extend(
            [
                {
                    "label": tr(key="prompt.edit"),
                    "hint": tr(key="prompt.edit_hint"),
                    "action": True,
                },
                {
                    "label": tr(key="prompt.delete"),
                    "hint": tr(key="prompt.delete_hint"),
                    "action": True,
                },
            ]
        )
        status = ""

        if prompt.name == active_name:
            status = tr(key="prompt.active")

        choice = await card_menu(
            items=items,
            title=prompt.name,
            status=status,
            facts=[*preview],
            expand=True,
        )

        if choice is None:
            return

        offset = 0

        if prompt.name != active_name:
            if choice == 0:
                select_user_prompt(name=prompt.name)
                return

            offset = 1

        if choice == offset:
            await open_in_editor(path=str(prompt.path))
            return

        if choice == offset + 1 and await confirm_delete(
            question=tr(key="prompt.delete_q", name=prompt.name)
        ):
            delete_user_prompt(name=prompt.name)
            return

    return None


async def _create_prompt_interactive() -> None:
    """Create and open a named prompt"""
    name = await overlays.ask_text(
        label=f"{tr(key='prompt.name')}:",
        validate=_prompt_name_error,
    )

    if not name:
        return

    prompt = create_user_prompt(name=name)
    await open_in_editor(path=str(prompt.path))
    return None


async def prompt_interactive() -> None:
    """Open prompt enablement and saved prompt management"""

    while True:
        prompts = list_user_prompts()
        active_name = get(key="active_user_prompt", default="")
        enabled = bool(get(key="user_prompt_enabled", default=True))

        if enabled:
            toggle_label = tr(key="prompt.disable")
            toggle_icon = "●"
            toggle_style = "success"
            status = tr(key="prompt.enabled")
            status_style = "success"
        else:
            toggle_label = tr(key="prompt.enable")
            toggle_icon = "○"
            toggle_style = "muted"
            status = tr(key="prompt.disabled")
            status_style = "muted"

        items = [
            {
                "label": toggle_label,
                "hint": tr(key="prompt.toggle_hint"),
                "icon": toggle_icon,
                "icon_style": toggle_style,
                "action": True,
            }
        ]
        items.extend(
            _prompt_item(prompt=prompt, active_name=active_name) for prompt in prompts
        )
        items.append(
            {
                "label": tr(key="prompt.create"),
                "hint": tr(key="prompt.create_hint"),
                "action": True,
            }
        )
        choice = await card_menu(
            items=items,
            title=tr(key="prompt.title"),
            status=status,
            status_style=status_style,
            facts=[facts_line(tr(key="prompt.saved"), str(len(prompts)))],
        )

        if choice is None:
            return

        if choice == 0:
            set_value(key="user_prompt_enabled", value=not enabled)
            continue

        if choice == len(prompts) + 1:
            await _create_prompt_interactive()
            continue

        await _prompt_action(prompt=prompts[choice - 1], active_name=active_name)
