"""Configure helper and image model routes and their usage through command menus

Constants:
    _HELPER_ACTIONS - Defines configurable LLM helper actions and their labels

Functions:
    _available_models - Returns enabled provider models with parallel provider and group metadata
    _choose_route - Selects one explicit model route for a helper kind
    _choose_image_mode - Selects when the image model handles attached images
    _choose_action_route - Selects the helper or main agent for one action
    helpers_interactive - Opens helper model and routing settings
"""

from __future__ import annotations

import config
from apis.config import get_provider_balance
from apis.helper_models import action_uses_helper, image_mode, route_label, set_route
from apis.models import ApiModelInfo
from apis.registry import get_definitions
from commands.menus._style import card_menu
from config.i18n import t as tr
from ui.menu import select_api_model_menu

_HELPER_ACTIONS = ("compress", "autoprune", "recap", "poke", "commit", "reflect", "insights")


def _available_models() -> tuple[list[ApiModelInfo], list[str], list[str]]:
    """Return enabled provider models with parallel provider and group metadata"""
    active = config.get_active_api()
    definitions = get_definitions()
    provider_ids: list[str] = []

    if active:
        provider_ids.append(active)

    provider_ids.extend(
        provider_id
        for provider_id, definition in definitions.items()
        if provider_id != active and definition.enabled
    )
    models: list[ApiModelInfo] = []
    providers: list[str] = []
    labels: list[str] = []

    for provider_id in provider_ids:
        definition = definitions[provider_id]
        balance = get_provider_balance(provider_id=provider_id)

        if balance:
            label = f"{definition.name} · {balance:g}$"
        else:
            label = definition.name

        for model in definition.models:
            models.append(model)
            providers.append(provider_id)
            labels.append(label)

    return models, providers, labels


async def _choose_route(kind: str) -> None:
    """Select one explicit model route for a helper kind"""
    models, providers, labels = _available_models()

    if not models:
        return

    choice = await select_api_model_menu(
        api_models=models,
        current_id=str(config.get(key=f"{kind}_model", default="")),
        group_labels=labels,
        title=tr(key=f"helpers.{kind}_title"),
    )

    if choice is not None:
        set_route(
            kind=kind,
            provider_id=providers[choice],
            model_id=models[choice].id,
        )


async def _choose_image_mode() -> None:
    """Select when the image model handles attached images"""
    current = image_mode()
    choice = await card_menu(
        items=[
            {
                "label": tr(key="helpers.image_fallback"),
                "hint": tr(key="helpers.image_fallback_hint"),
                "active": current == "fallback",
            },
            {
                "label": tr(key="helpers.image_all"),
                "hint": tr(key="helpers.image_all_hint"),
                "active": current == "all",
            },
        ],
        title=tr(key="helpers.image_mode"),
    )

    if choice is not None:
        config.set_value(key="image_model_mode", value=("fallback", "all")[choice])


async def _choose_action_route(action: str) -> None:
    """Select the helper or main agent for one action"""
    uses_helper = action_uses_helper(action=action)
    choice = await card_menu(
        items=[
            {
                "label": tr(key="helpers.use_agent"),
                "hint": tr(key="helpers.use_agent_hint"),
                "active": not uses_helper,
            },
            {
                "label": tr(key="helpers.use_helper"),
                "hint": tr(key="helpers.use_helper_hint"),
                "active": uses_helper,
            },
        ],
        title=tr(key=f"helpers.action_{action}"),
    )

    if choice is not None:
        config.set_value(key=f"helper_{action}", value=choice == 1)


async def helpers_interactive() -> None:
    """Open helper model and routing settings"""

    while True:
        helper_route = route_label(kind="helper")
        image_route = route_label(kind="image")
        current_image_mode = image_mode()
        helper = helper_route or tr(key="helpers.not_selected")
        image = image_route or tr(key="helpers.not_selected")

        if helper_route:
            helper_style = "accent"
        else:
            helper_style = "dim"

        if image_route:
            image_style = "accent"
        else:
            image_style = "dim"

        items = [
            {
                "label": tr(key="helpers.helper_model"),
                "hint": tr(key="helpers.helper_hint"),
                "badge": helper,
                "badge_style": helper_style,
            },
            {
                "label": tr(key="helpers.image_model"),
                "hint": tr(key="helpers.image_hint"),
                "badge": image,
                "badge_style": image_style,
            },
            {
                "label": tr(key="helpers.image_mode"),
                "hint": tr(key=f"helpers.image_{current_image_mode}_hint"),
                "badge": tr(key=f"helpers.image_{current_image_mode}"),
                "badge_style": "accent",
            },
        ]

        for action in _HELPER_ACTIONS:
            uses_helper = action_uses_helper(action=action)

            if uses_helper:
                badge = tr(key="helpers.helper_short")
                style = "accent"
            else:
                badge = tr(key="helpers.agent_short")
                style = "dim"

            items.append(
                {
                    "label": tr(key=f"helpers.action_{action}"),
                    "hint": tr(key=f"helpers.action_{action}_hint"),
                    "badge": badge,
                    "badge_style": style,
                }
            )

        choice = await card_menu(
            items=items,
            title=tr(key="helpers.title"),
            facts=[tr(key="helpers.description")],
        )

        if choice is None:
            return

        if choice == 0:
            await _choose_route(kind="helper")
        elif choice == 1:
            await _choose_route(kind="image")
        elif choice == 2:
            await _choose_image_mode()
        else:
            await _choose_action_route(action=_HELPER_ACTIONS[choice - 3])
