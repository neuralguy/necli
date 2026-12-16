from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ModelConfigurationView, ProviderCommand
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.provider_usage import format_provider_usage

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _reload_routes(*, services: FrontendServices) -> None:
    """Reload provider definitions after router configuration changes"""
    services.providers.execute(
        ProviderCommand(provider_id="", action="reload")
    )
    services.runtime.invalidate_model()


def _available_routes(*, services: FrontendServices) -> list[tuple[dict, ModelConfigurationView, str]]:
    """Return selectable enabled provider models for router membership"""
    rows: list[tuple[dict, ModelConfigurationView, str]] = []

    for provider in services.providers.list_providers():
        if provider.descriptor.capabilities.composite or not provider.enabled:
            continue

        rows.extend(
            (
                {"provider_id": provider.descriptor.id, "model_id": model.model_id},
                model,
                provider.descriptor.name,
            )
            for model in provider.models
        )

    return rows


async def _pick_routes(*, services: FrontendServices, ui: UiDependencies, shell: Shell, selected: list[dict] | None = None) -> list[dict] | None:
    """Open the multi-select model picker for router membership"""
    translate = ui.localization.t
    available = _available_routes(services=services)

    if selected is None:
        selected = []

    selected_keys = {
        (route["provider_id"], route["model_id"]) for route in selected
    }
    result = await card_menu(
        items=[
            {
                "label": f"{model.display_name} · {provider_name} · {model.model_id}",
            }
            for _route, model, provider_name in available
        ],
        title=translate(key="routers.pick_models"),
        facts=[translate(key="routers.pick_hint")],
        multi=True,
        split_focus=True,
        framed=True,
        shell=shell,
        ui=ui,
        checked={
            index
            for index, (route, _model, _provider) in enumerate(available)
            if (route["provider_id"], route["model_id"]) in selected_keys
        },
    )

    if not isinstance(result, tuple):
        return None

    choice, checked = result

    if choice is None:
        return None

    routes = [
        route
        for index, (route, _model, _provider) in enumerate(available)
        if index in checked
    ]

    if not routes:
        return None

    return routes


def _next_router_id(routers: list[dict]) -> str:
    """Return the first unused generated router identifier"""
    used = {router["id"] for router in routers}
    index = 1

    while f"router-{index}" in used:
        index += 1

    return f"router-{index}"


def _route_title(*, route: dict, services: FrontendServices, ui: UiDependencies) -> tuple[str, str]:
    """Return display name and provider details for one router route"""
    provider = services.providers.get_provider(provider_id=route["provider_id"])

    if provider is None:
        return route["model_id"], facts_line(route["provider_id"], route["model_id"], ui=ui)

    model = next(
        (model for model in provider.models if model.model_id == route["model_id"]),
        None,
    )

    if model is None:
        name = route["model_id"]
    else:
        name = model.display_name

    hint = facts_line(provider.descriptor.name, route["model_id"], ui=ui)

    if provider.descriptor.capabilities.usage_reporting and provider.authenticated:
        usage = services.providers.usage(provider_id=route["provider_id"]).values
        hint = facts_line(hint, format_provider_usage(usage=usage), ui=ui)

    return name, hint


async def _create_router(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Collect a new router name and selected routes"""
    name = await overlays.ask_text(label=f"{ui.localization.t(key='routers.field_name')}:", shell=shell, ui=ui)

    if not name or not name.strip():
        return

    routes = await _pick_routes(services=services, ui=ui, shell=shell)

    if not routes:
        return

    service = services.providers
    service.execute(
        ProviderCommand(
            provider_id=_next_router_id(routers=list(service.routers())),
            values={"name": name.strip(), "routes": routes},
            action="router_save",
        )
    )
    _reload_routes(services=services)


async def _router_detail(*, router_id: str, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open route ordering and deletion actions for one router"""
    translate = ui.localization.t
    cursor = 0

    while True:
        service = services.providers
        router = next(
            (router for router in service.routers() if router["id"] == router_id),
            None,
        )

        if router is None:
            return

        items: list[dict] = []

        for index, route in enumerate(router["routes"]):
            label, hint = _route_title(services=services, route=route, ui=ui)
            items.append({"label": f"{index + 1}. {label}", "badge": hint})

        mode_key = f"routers.{router['mode']}"

        timeout_label = translate(key="routers.timeout_off")

        if router["timeout_seconds"] is not None:
            timeout_label = f"{router['timeout_seconds']:g} s"

        items.extend(
            [
                {
                    "icon": ui.settings.get(key="menu_icons.plan"),
                    "icon_style": "info",
                    "action": True,
                    "label": translate(key="routers.change_models"),
                    "hint": translate(key="routers.change_models_hint"),
                },
                {"label": translate(key="routers.timeout"), "badge": timeout_label, "action": True},
                {"label": translate(key="routers.mode"), "badge": translate(key=mode_key), "action": True},
                {
                    "icon": ui.settings.get(key="menu_icons.delete"),
                    "icon_style": "error",
                    "role": "error",
                    "action": True,
                    "label": translate(key="routers.delete"),
                },
            ]
        )

        if router["mode"] == "sequential":
            items.extend([
                {"label": translate(key="routers.rounds"), "badge": str(router["rounds"]), "action": True},
                {"label": translate(key="routers.round_delay_seconds"), "badge": f"{router['round_delay_seconds']:g} s", "action": True},
            ])

        if router["mode"] == "automatic":
            decision_label = translate(key="routers.use_helper")

            if router["decision_route"] is not None:
                decision_label = _route_title(route=router["decision_route"], services=services, ui=ui)[0]

            items.extend([
                {"label": translate(key="routers.decision_model"), "badge": decision_label, "action": True},
                {"label": translate(key="routers.routing_hint"), "badge": router["routing_hint"], "action": True},
            ])

        choice = await card_menu(
            current=cursor,
            items=items,
            title=router["name"],
            status=(
                f"{translate(key='routers.balance')}: "
                f"{service.execute(ProviderCommand(provider_id=router_id, action='router_balance')):g}$"
            ),
            facts=[translate(key=mode_key), translate(key="routers.strength_order")],
            framed=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice
        route_count = len(router["routes"])

        if choice == route_count:
            routes = await _pick_routes(services=services, ui=ui, shell=shell, selected=router["routes"])

            if routes:
                existing_order = {
                    (route["provider_id"], route["model_id"]): index
                    for index, route in enumerate(router["routes"])
                }
                routes.sort(
                    key=lambda route: existing_order.get(
                        (route["provider_id"], route["model_id"]),
                        len(existing_order),
                    )
                )
                services.providers.execute(
                    ProviderCommand(
                        provider_id=router_id,
                        values={"name": router["name"], "routes": routes},
                        action="router_save",
                    )
                )
                _reload_routes(services=services)

            continue

        if choice == route_count + 3:
            if await confirm_delete(
                question=translate(key="routers.delete_q", name=router["name"]),
                shell=shell,
                ui=ui,
            ):
                services.providers.execute(
                    ProviderCommand(provider_id=router_id, action="router_remove")
                )

                if (
                    services.settings.get(key="active_api", default="") == "routers"
                    and services.settings.get(key="active_api_model", default="") == router_id
                ):
                    route = router["routes"][0]
                    services.settings.set_values(values={"active_api": route["provider_id"], "active_api_model": route["model_id"]})

                _reload_routes(services=services)
                return

            continue

        if choice == route_count + 1:
            label = translate(key="routers.timeout_hint")

            while True:
                raw = await overlays.ask_text(label=label, shell=shell, ui=ui)

                if raw is None:
                    break

                try:
                    timeout_seconds = None

                    if raw.strip():
                        timeout_seconds = float(raw)

                        if timeout_seconds == 0:
                            timeout_seconds = None

                    services.providers.execute(
                        ProviderCommand(
                            provider_id=router_id,
                            values={"timeout_seconds": timeout_seconds},
                            action="router_settings",
                        )
                    )
                except ValueError:
                    label = translate(key="routers.timeout_invalid")
                    continue

                _reload_routes(services=services)
                break

            continue

        if choice == route_count + 2:
            modes = ("sequential", "parallel", "automatic")
            selected = await card_menu(
                items=[{"label": translate(key=f"routers.{mode}")} for mode in modes],
                current=modes.index(router["mode"]), title=translate(key="routers.mode"), framed=True, shell=shell, ui=ui,
            )

            if selected is not None:
                services.providers.execute(command=ProviderCommand(provider_id=router_id, values={"mode": modes[selected]}, action="router_settings"))
                _reload_routes(services=services)

            continue

        if router["mode"] == "sequential" and choice in (route_count + 4, route_count + 5):
            if choice == route_count + 4:
                setting, parse = "rounds", int
            else:
                setting, parse = "round_delay_seconds", float

            label = translate(key=f"routers.{setting}_hint")

            while True:
                raw = await overlays.ask_text(label=label, shell=shell, ui=ui)

                if raw is None:
                    break

                try:
                    services.providers.execute(command=ProviderCommand(
                        provider_id=router_id, values={setting: parse(raw)}, action="router_settings",
                    ))
                except ValueError:
                    label = translate(key=f"routers.{setting}_invalid")
                    continue

                _reload_routes(services=services)
                break

            continue

        if choice == route_count + 4:
            selected = await card_menu(
                items=[{"label": translate(key="routers.use_helper")}, {"label": translate(key="routers.choose_decision_model")}],
                title=translate(key="routers.decision_model"), framed=True, shell=shell, ui=ui,
            )

            if selected is None:
                continue

            decision_route = None

            if selected == 1:
                available = _available_routes(services=services)
                model_index = await card_menu(
                    items=[{"label": f"{model.display_name} · {provider} · {model.model_id}"} for _, model, provider in available],
                    title=translate(key="routers.decision_model"), framed=True, shell=shell, ui=ui,
                )

                if model_index is None:
                    continue

                decision_route = available[model_index][0]

            services.providers.execute(command=ProviderCommand(provider_id=router_id, values={"decision_route": decision_route}, action="router_settings"))
            _reload_routes(services=services)
            continue

        if choice == route_count + 5:
            hint = await overlays.ask_text(label=translate(key="routers.routing_hint_prompt"), shell=shell, ui=ui)

            if hint is not None:
                if hint.strip() == "-":
                    hint = ""

                services.providers.execute(command=ProviderCommand(provider_id=router_id, values={"routing_hint": hint}, action="router_settings"))
                _reload_routes(services=services)

            continue

        actions = [
            {"label": translate(key="routers.move_up"), "action": True},
            {"label": translate(key="routers.move_down"), "action": True},
        ]

        if route_count > 1:
            actions.append({"label": translate(key="routers.remove_model"), "role": "error", "action": True})

        action = await card_menu(
            items=actions,
            title=_route_title(services=services, route=router["routes"][choice], ui=ui)[0],
            facts=[
                facts_line(
                    translate(key="routers.position", n=choice + 1),
                    translate(key="routers.total", n=route_count),
                    ui=ui,
                )
            ],
            framed=True,
            shell=shell,
            ui=ui,
        )

        if action == 0:
            services.providers.execute(
                ProviderCommand(provider_id=router_id, values={"index": choice, "offset": -1}, action="router_move")
            )
            _reload_routes(services=services)
        elif action == 1:
            services.providers.execute(
                ProviderCommand(provider_id=router_id, values={"index": choice, "offset": 1}, action="router_move")
            )
            _reload_routes(services=services)
        elif action == 2:
            routes = list(router["routes"])
            del routes[choice]
            services.providers.execute(
                ProviderCommand(
                    provider_id=router_id,
                    values={"name": router["name"], "routes": routes},
                    action="router_save",
                )
            )
            _reload_routes(services=services)


async def routers_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open the router list and create action"""
    translate = ui.localization.t
    cursor = 0

    while True:
        service = services.providers
        routers = list(service.routers())
        items = [
            {
                "label": router["name"],
                "badge": f"{service.execute(ProviderCommand(provider_id=router['id'], action='router_balance')):g}$",
            }
            for router in routers
        ]
        items.append(
            {
                "icon": "+",
                "icon_style": "accent",
                "role": "accent",
                "action": True,
                "label": translate(key="routers.create"),
                "hint": translate(key="routers.create_hint"),
            }
        )
        choice = await card_menu(current=cursor, items=items, title=translate(key="routers.title"), framed=True, shell=shell, ui=ui)

        if choice is None:
            return

        cursor = choice

        if choice == len(routers):
            await _create_router(services=services, shell=shell, ui=ui)
        else:
            await _router_detail(services=services, router_id=routers[choice]["id"], shell=shell, ui=ui)