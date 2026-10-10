from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ModelConfigurationView, ProviderCommand
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _reload_routes(*, services: FrontendServices) -> None:
    """Reload provider definitions after router configuration changes"""
    services.providers.execute(ProviderCommand(provider_id="", action="reload"))
    services.runtime.invalidate_model()


def _available_routes(
    *, services: FrontendServices
) -> list[tuple[dict, ModelConfigurationView, str]]:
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


async def _pick_routes(
    *,
    services: FrontendServices,
    ui: UiDependencies,
    shell: Shell,
    selected: list[dict] | None = None,
) -> list[dict] | None:
    """Open the multi-select model picker for router membership"""
    translate = ui.localization.t
    available = _available_routes(services=services)

    if selected is None:
        selected = []

    selected_keys = {(route["provider_id"], route["model_id"]) for route in selected}
    result = await card_menu(
        items=[
            {
                "label": model.display_name,
                "hint": f"{provider_name} · {model.model_id}",
                "cols": [f"${model.input_price:.2f}", f"${model.output_price:.2f}"],
            }
            for _route, model, provider_name in available
        ],
        title=translate(key="routers.pick_models"),
        facts=[translate(key="routers.pick_hint")],
        multi=True,
        expand=True,
        split_focus=True,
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
        route for index, (route, _model, _provider) in enumerate(available) if index in checked
    ]

    if len(routes) < 2:
        return None

    return routes


def _next_router_id(routers: list[dict]) -> str:
    """Return the first unused generated router identifier"""
    used = {router["id"] for router in routers}
    index = 1

    while f"router-{index}" in used:
        index += 1

    return f"router-{index}"


def _route_title(*, route: dict, services: FrontendServices) -> tuple[str, str]:
    """Return display name and provider details for one router route"""
    provider = services.providers.get_provider(provider_id=route["provider_id"])

    if provider is None:
        return route["model_id"], f"{route['provider_id']} · {route['model_id']}"

    model = next(
        (model for model in provider.models if model.model_id == route["model_id"]),
        None,
    )

    if model is None:
        name = route["model_id"]
    else:
        name = model.display_name

    return name, f"{provider.descriptor.name} · {route['model_id']}"


async def _create_router(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Collect a new router name and selected routes"""
    name = await overlays.ask_text(
        label=f"{ui.localization.t(key='routers.field_name')}:", shell=shell, ui=ui
    )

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


async def _router_detail(
    *, router_id: str, services: FrontendServices, ui: UiDependencies, shell: Shell
) -> None:
    """Open route ordering and deletion actions for one router"""
    translate = ui.localization.t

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
            label, hint = _route_title(services=services, route=route)
            items.append({"label": f"{index + 1}. {label}", "hint": hint})

        mode_key = "routers.sequential"

        if router["parallel"]:
            mode_key = "routers.parallel"

        timeout_label = translate(key="routers.timeout_off")

        if router["timeout_seconds"] is not None:
            timeout_label = f"{router['timeout_seconds']:g} s"

        items.extend(
            [
                {
                    "icon": "☷",
                    "icon_style": "info",
                    "action": True,
                    "label": translate(key="routers.change_models"),
                    "hint": translate(key="routers.change_models_hint"),
                },
                {"label": translate(key="routers.timeout"), "hint": timeout_label, "action": True},
                {
                    "label": translate(key="routers.mode"),
                    "hint": translate(key=mode_key),
                    "action": True,
                },
                {
                    "icon": "×",
                    "icon_style": "error",
                    "role": "error",
                    "action": True,
                    "label": translate(key="routers.delete"),
                    "hint": translate(key="routers.delete_hint"),
                },
            ]
        )

        choice = await card_menu(
            items=items,
            title=router["name"],
            status=(
                f"{translate(key='routers.balance')}: "
                f"{service.execute(ProviderCommand(provider_id=router_id, action='router_balance')):g}$"
            ),
            facts=[translate(key=mode_key)],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        route_count = len(router["routes"])

        if choice == route_count:
            routes = await _pick_routes(
                services=services, ui=ui, shell=shell, selected=router["routes"]
            )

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
                    services.settings.set_value(
                        key="active_api", value=router["routes"][0]["provider_id"]
                    )
                    services.settings.set_value(
                        key="active_api_model", value=router["routes"][0]["model_id"]
                    )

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
                            values={
                                "timeout_seconds": timeout_seconds,
                                "parallel": router["parallel"],
                            },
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
            services.providers.execute(
                ProviderCommand(
                    provider_id=router_id,
                    values={
                        "timeout_seconds": router["timeout_seconds"],
                        "parallel": not router["parallel"],
                    },
                    action="router_settings",
                )
            )
            _reload_routes(services=services)
            continue

        action = await card_menu(
            items=[
                {"label": translate(key="routers.move_up"), "action": True},
                {"label": translate(key="routers.move_down"), "action": True},
                {
                    "label": translate(key="routers.remove_model"),
                    "role": "error",
                    "action": True,
                },
            ],
            title=_route_title(services=services, route=router["routes"][choice])[0],
            facts=[
                facts_line(
                    translate(key="routers.position", n=choice + 1),
                    translate(key="routers.total", n=route_count),
                )
            ],
            shell=shell,
            ui=ui,
        )

        if action == 0:
            services.providers.execute(
                ProviderCommand(
                    provider_id=router_id,
                    values={"index": choice, "offset": -1},
                    action="router_move",
                )
            )
            _reload_routes(services=services)
        elif action == 1:
            services.providers.execute(
                ProviderCommand(
                    provider_id=router_id,
                    values={"index": choice, "offset": 1},
                    action="router_move",
                )
            )
            _reload_routes(services=services)
        elif action == 2 and route_count > 2:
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


async def routers_interactive(
    *, services: FrontendServices, ui: UiDependencies, shell: Shell
) -> None:
    """Open the router list and create action"""
    translate = ui.localization.t

    while True:
        service = services.providers
        routers = list(service.routers())
        items = [
            {
                "label": router["name"],
                "hint": " → ".join(
                    _route_title(services=services, route=route)[0] for route in router["routes"]
                ),
                "cols": [
                    f"{service.execute(ProviderCommand(provider_id=router['id'], action='router_balance')):g}$"
                ],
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
        choice = await card_menu(
            items=items, title=translate(key="routers.title"), shell=shell, ui=ui
        )

        if choice is None:
            return

        if choice == len(routers):
            await _create_router(services=services, shell=shell, ui=ui)
        else:
            await _router_detail(
                services=services, router_id=routers[choice]["id"], shell=shell, ui=ui
            )
