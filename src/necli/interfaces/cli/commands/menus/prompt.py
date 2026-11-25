from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.core.models.prompts import UserPrompt
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import ask_text
from necli.interfaces.cli.ui.text_layout import clip_visible

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _prompt_name_error(name: str, *, user_prompts: UserPromptRepository, ui: UiDependencies) -> str | None:
    """Validate a new prompt name for inline input feedback"""
    normalized = name.strip()

    if (
        not normalized
        or normalized in {".", ".."}
        or any(character in normalized for character in ("/", "\\", "\x00", "\n", "\r"))
    ):
        return ui.localization.t(key="prompt.name_invalid")

    if any(prompt.name == normalized for prompt in user_prompts.list_user_prompts()):
        return ui.localization.t(key="prompt.name_exists")

    return None


def _prompt_item(prompt: UserPrompt, active_name: str, *, ui: UiDependencies) -> dict:
    """Build one menu row for a saved prompt"""
    lines = prompt.text.splitlines()

    if lines:
        hint = clip_visible(s=lines[0], width=100)
    else:
        hint = ui.localization.t(key="prompt.empty")

    if prompt.name == active_name:
        icon = ui.settings.get(key="menu_icons.enabled")
        icon_style = "success"
        badge = ui.localization.t(key="prompt.active")
    else:
        icon = ui.settings.get(key="menu_icons.unknown")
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


async def _prompt_action(prompt: UserPrompt, active_name: str, *, services: FrontendServices, ui: UiDependencies, shell: Shell, user_prompts: UserPromptRepository) -> None:
    """Open selection, editing, and deletion actions for one prompt"""
    cursor = 0
    preview = prompt.text.splitlines()[:5]

    if not preview:
        preview = [ui.localization.t(key="prompt.empty")]

    while True:
        items = []

        if prompt.name != active_name:
            items.append(
                {
                    "label": ui.localization.t(key="prompt.select"),
                    "hint": ui.localization.t(key="prompt.select_hint"),
                    "action": True,
                }
            )

        items.extend(
            [
                {
                    "label": ui.localization.t(key="prompt.edit"),
                    "hint": ui.localization.t(key="prompt.edit_hint"),
                    "action": True,
                },
                {
                    "label": ui.localization.t(key="prompt.delete"),
                    "hint": ui.localization.t(key="prompt.delete_hint"),
                    "action": True,
                },
            ]
        )
        status = ""

        if prompt.name == active_name:
            status = ui.localization.t(key="prompt.active")

        choice = await card_menu(
            current=cursor,
            items=items,
            title=prompt.name,
            status=status,
            facts=[*preview],
            expand=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice
        offset = 0

        if prompt.name != active_name:
            if choice == 0:
                user_prompts.select_user_prompt(name=prompt.name)
                return

            offset = 1

        if choice == offset:
            text = await ask_text(label=f"{ui.localization.t(key='prompt.edit')}:", default=prompt.text, shell=shell, ui=ui)

            if text is not None:
                user_prompts.update_user_prompt(name=prompt.name, text=text)
            return

        if choice == offset + 1 and await confirm_delete(
            question=ui.localization.t(key="prompt.delete_q", name=prompt.name), shell=shell, ui=ui
        ):
            user_prompts.delete_user_prompt(name=prompt.name)
            return

    return None


async def _create_prompt_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell, user_prompts: UserPromptRepository) -> None:
    """Create and open a named prompt"""
    name = await ask_text(
        label=f"{ui.localization.t(key='prompt.name')}:",
        validate=lambda value: _prompt_name_error(value, user_prompts=user_prompts, ui=ui),
        shell=shell,
        ui=ui,
    )

    if not name:
        return

    text = await ask_text(label=f"{ui.localization.t(key='prompt.create')}:", shell=shell, ui=ui)

    if text is None:
        return

    user_prompts.create_user_prompt(name=name, text=text)
    return None


async def prompt_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell, user_prompts: UserPromptRepository) -> None:
    """Open prompt enablement and saved prompt management"""
    cursor = 0

    while True:
        prompts = user_prompts.list_user_prompts()
        active_prompt = user_prompts.get_active_user_prompt()
        active_name = active_prompt.name if active_prompt is not None else ""
        enabled = bool(services.settings.get(key="user_prompt_enabled", default=True))

        if enabled:
            toggle_label = ui.localization.t(key="prompt.disable")
            toggle_icon = ui.settings.get(key="menu_icons.enabled")
            toggle_style = "success"
            status = ui.localization.t(key="prompt.enabled")
            status_style = "success"
        else:
            toggle_label = ui.localization.t(key="prompt.enable")
            toggle_icon = ui.settings.get(key="menu_icons.disabled")
            toggle_style = "muted"
            status = ui.localization.t(key="prompt.disabled")
            status_style = "muted"

        items = [
            {
                "label": toggle_label,
                "hint": ui.localization.t(key="prompt.toggle_hint"),
                "icon": toggle_icon,
                "icon_style": toggle_style,
                "action": True,
            }
        ]
        items.extend(
            _prompt_item(prompt=prompt, active_name=active_name, ui=ui) for prompt in prompts
        )
        items.append(
            {
                "label": ui.localization.t(key="prompt.create"),
                "hint": ui.localization.t(key="prompt.create_hint"),
                "action": True,
            }
        )
        choice = await card_menu(
            current=cursor,
            items=items,
            title=ui.localization.t(key="prompt.title"),
            framed=True,
            status=status,
            status_style=status_style,
            facts=[facts_line(ui.localization.t(key="prompt.saved"), str(len(prompts)), ui=ui)],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            services.settings.set_value(key="user_prompt_enabled", value=not enabled)
            continue

        if choice == len(prompts) + 1:
            await _create_prompt_interactive(services=services, ui=ui, shell=shell, user_prompts=user_prompts)
            continue

        await _prompt_action(prompt=prompts[choice - 1], active_name=active_name, services=services, ui=ui, shell=shell, user_prompts=user_prompts)
