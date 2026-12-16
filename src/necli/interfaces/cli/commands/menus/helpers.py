from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.application.model_routes import ModelRouteResolver
from necli.core.models.providers import ModelConfigurationView
from necli.core.ports.decisions import SUBQ_API_KEY_SETTING
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_api_model_menu
from necli.interfaces.cli.ui.provider_usage import format_provider_usage
from necli.interfaces.shared.settings_catalog import HELPER_ACTIONS

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _available_models(*, services: FrontendServices, ui: UiDependencies) -> tuple[list[ModelConfigurationView], list[str], list[str]]:
    """Return enabled provider models with parallel provider and group metadata"""
    active = services.settings.get(key="active_api", default="")
    service = services.providers
    provider_views = service.list_providers()
    ordered_providers = []

    if active:
        active_provider = service.get_provider(provider_id=active)

        if active_provider is not None:
            ordered_providers.append(active_provider)

    ordered_providers.extend(
        provider
        for provider in provider_views
        if provider.descriptor.id != active and provider.enabled
    )
    models: list[ModelConfigurationView] = []
    providers: list[str] = []
    labels: list[str] = []
    separator = ui.settings.get(key="symbols.separator")

    for provider in ordered_providers:
        label = provider.descriptor.name

        usage = service.usage(provider_id=provider.descriptor.id).values

        if provider.descriptor.capabilities.usage_reporting:
            label = f"{label}{separator}{format_provider_usage(usage=usage)}"
        elif usage.get("balance"):
            label = f"{label}{separator}{usage['balance']:g}$"

        for model in provider.models:
            models.append(model)
            providers.append(provider.descriptor.id)
            labels.append(label)

    return models, providers, labels


async def _choose_route(kind: str, *, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Select one explicit model route for a helper kind"""
    tr = ui.localization.t
    models, providers, labels = _available_models(services=services, ui=ui)

    if not models:
        return

    choice = await select_api_model_menu(
        api_models=models,
        current_id=str(services.settings.get(key=f"{kind}_model", default="")),
        group_labels=labels,
        title=tr(key=f"helpers.{kind}_title"),
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        ModelRouteResolver(settings=services.settings, providers=services.providers).set_route(
            kind=kind,
            provider_id=providers[choice],
            model_id=models[choice].model_id,
        )


async def _choose_image_mode(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Select when the image model handles attached images"""
    tr = ui.localization.t
    current = ModelRouteResolver(settings=services.settings, providers=services.providers).image_mode()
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
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        services.settings.set_value(key="image_model_mode", value=("fallback", "all")[choice])


async def _choose_action_route(action: str, *, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Select the helper or main agent for one action"""
    tr = ui.localization.t
    uses_helper = ModelRouteResolver(settings=services.settings, providers=services.providers).action_uses_helper(action=action)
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
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        services.settings.set_value(key=f"helper_{action}", value=choice == 1)


async def helpers_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open helper model and routing settings"""
    tr = ui.localization.t
    cursor = 0

    while True:
        resolver = ModelRouteResolver(settings=services.settings, providers=services.providers)
        helper_route = resolver.route_label(kind="helper")
        image_route = resolver.route_label(kind="image")
        current_image_mode = resolver.image_mode()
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

        for action in HELPER_ACTIONS:
            uses_helper = resolver.action_uses_helper(action=action)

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

        credential_start = len(items)
        credentials = (
            ("transcription", "groq_transcription_api_key"),
            ("subq", SUBQ_API_KEY_SETTING),
        )

        for name, setting in credentials:
            status = "helpers.api_key_unset"

            if services.settings.get(key=setting, default=""):
                status = "helpers.api_key_configured"

            items.append({
                "label": tr(key=f"helpers.{name}"),
                "hint": tr(key=f"helpers.{name}_hint"),
                "badge": tr(key=status),
            })

        choice = await card_menu(
            current=cursor,
            items=items,
            title=tr(key="helpers.title"),
            framed=True,
            facts=[tr(key="helpers.description")],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            await _choose_route(services=services, kind="helper", ui=ui, shell=shell)
        elif choice == 1:
            await _choose_route(services=services, kind="image", ui=ui, shell=shell)
        elif choice == 2:
            await _choose_image_mode(services=services, ui=ui, shell=shell)
        elif choice >= credential_start:
            name, setting = credentials[choice - credential_start]
            value = await overlays.ask_text(label=tr(key=f"helpers.{name}_key"), password=True, ui=ui, shell=shell)
            value = (value or "").strip()

            if value:
                if value.casefold() == "off":
                    value = ""

                services.settings.set_value(key=setting, value=value)
        else:
            await _choose_action_route(services=services, action=HELPER_ACTIONS[choice - 3], ui=ui, shell=shell)
