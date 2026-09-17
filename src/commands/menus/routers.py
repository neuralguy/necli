"""Create, edit, order, and remove model fallback routers through command menus

Functions:
    _reload_routes: Reloads provider definitions after router configuration changes
    _available_routes: Returns selectable enabled provider models for router membership
    _pick_routes: Opens the multi-select model picker for router membership
    _next_router_id: Returns the first unused generated router identifier
    _route_title: Returns display name and provider details for one router route
    _create_router: Collects a new router name and selected routes
    _router_detail: Opens route ordering and deletion actions for one router
    routers_interactive: Opens the router list and create action
"""

from __future__ import annotations

import config
from apis.agent_adapter import invalidate_api_llm
from apis.config import (
    get_router,
    get_router_balance,
    list_routers,
    move_router_route,
    remove_router,
    save_router,
    set_router_settings,
)
from apis.models import ApiModelInfo
from apis.registry import get_definition, get_definitions, reload_providers
from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from ui import overlays


def _reload_routes() -> None:
    """Reload provider definitions after router configuration changes"""
    reload_providers()
    invalidate_api_llm()


def _available_routes() -> list[tuple[dict, ApiModelInfo, str]]:
    """Return selectable enabled provider models for router membership"""
    rows: list[tuple[dict, ApiModelInfo, str]] = []

    for provider_id, definition in get_definitions().items():
        if provider_id == "routers" or not definition.enabled:
            continue

        rows.extend(
            (
                {"provider_id": provider_id, "model_id": model.id},
                model,
                definition.name,
            )
            for model in definition.models
        )

    return rows


async def _pick_routes(selected: list[dict] | None = None) -> list[dict] | None:
    """Open the multi-select model picker for router membership"""
    available = _available_routes()

    if selected is None:
        selected = []

    selected_keys = {
        (route["provider_id"], route["model_id"]) for route in selected
    }
    result = await card_menu(
        items=[
            {
                "label": model.display_name,
                "hint": f"{provider_name} · {model.id}",
                "cols": [f"${model.input_price:.2f}", f"${model.output_price:.2f}"],
            }
            for _route, model, provider_name in available
        ],
        title=tr(key="routers.pick_models"),
        facts=[tr(key="routers.pick_hint")],
        multi=True,
        expand=True,
        split_focus=True,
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


def _route_title(route: dict) -> tuple[str, str]:
    """Return display name and provider details for one router route"""
    definition = get_definition(provider_id=route["provider_id"])

    if definition is None:
        return route["model_id"], f"{route['provider_id']} · {route['model_id']}"

    model = definition.get_model_info(model_id=route["model_id"])

    if model is None:
        name = route["model_id"]
    else:
        name = model.display_name

    return name, f"{definition.name} · {route['model_id']}"


async def _create_router() -> None:
    """Collect a new router name and selected routes"""
    name = await overlays.ask_text(label=f"{tr(key='routers.field_name')}:")

    if not name or not name.strip():
        return

    routes = await _pick_routes()

    if not routes:
        return

    save_router(
        router_id=_next_router_id(routers=list_routers()),
        name=name.strip(),
        routes=routes,
    )
    _reload_routes()


async def _router_detail(router_id: str) -> None:
    """Open route ordering and deletion actions for one router"""

    while True:
        router = get_router(router_id=router_id)

        if router is None:
            return

        items: list[dict] = []

        for index, route in enumerate(router["routes"]):
            label, hint = _route_title(route=route)
            items.append({"label": f"{index + 1}. {label}", "hint": hint})

        mode_key = "routers.sequential"

        if router["parallel"]:
            mode_key = "routers.parallel"

        timeout_label = tr(key="routers.timeout_off")

        if router["timeout_seconds"] is not None:
            timeout_label = f"{router['timeout_seconds']:g} s"

        items.extend(
            [
                {
                    "icon": "☷",
                    "icon_style": "info",
                    "action": True,
                    "label": tr(key="routers.change_models"),
                    "hint": tr(key="routers.change_models_hint"),
                },
                {"label": tr(key="routers.timeout"), "hint": timeout_label, "action": True},
                {"label": tr(key="routers.mode"), "hint": tr(key=mode_key), "action": True},
                {
                    "icon": "×",
                    "icon_style": "error",
                    "role": "error",
                    "action": True,
                    "label": tr(key="routers.delete"),
                    "hint": tr(key="routers.delete_hint"),
                },
            ]
        )

        choice = await card_menu(
            items=items,
            title=router["name"],
            status=(
                f"{tr(key='routers.balance')}: "
                f"{get_router_balance(router_id=router_id):g}$"
            ),
            facts=[tr(key=mode_key)],
        )

        if choice is None:
            return

        route_count = len(router["routes"])

        if choice == route_count:
            routes = await _pick_routes(selected=router["routes"])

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
                save_router(
                    router_id=router_id,
                    name=router["name"],
                    routes=routes,
                )
                _reload_routes()

            continue

        if choice == route_count + 3:
            if await confirm_delete(
                question=tr(key="routers.delete_q", name=router["name"])
            ):
                remove_router(router_id=router_id)

                if (
                    config.get_active_api() == "routers"
                    and config.get_active_api_model() == router_id
                ):
                    config.set_active_api(provider_id=router["routes"][0]["provider_id"])
                    config.set_active_api_model(model_id=router["routes"][0]["model_id"])

                _reload_routes()
                return

            continue

        if choice == route_count + 1:
            label = tr(key="routers.timeout_hint")

            while True:
                raw = await overlays.ask_text(label=label)

                if raw is None:
                    break

                try:
                    timeout_seconds = None

                    if raw.strip():
                        timeout_seconds = float(raw)

                        if timeout_seconds == 0:
                            timeout_seconds = None

                    set_router_settings(
                        router_id=router_id, timeout_seconds=timeout_seconds,
                        parallel=router["parallel"],
                    )
                except ValueError:
                    label = tr(key="routers.timeout_invalid")
                    continue

                _reload_routes()
                break

            continue

        if choice == route_count + 2:
            set_router_settings(
                router_id=router_id, timeout_seconds=router["timeout_seconds"],
                parallel=not router["parallel"],
            )
            _reload_routes()
            continue

        action = await card_menu(
            items=[
                {"label": tr(key="routers.move_up"), "action": True},
                {"label": tr(key="routers.move_down"), "action": True},
                {
                    "label": tr(key="routers.remove_model"),
                    "role": "error",
                    "action": True,
                },
            ],
            title=_route_title(route=router["routes"][choice])[0],
            facts=[
                facts_line(
                    tr(key="routers.position", n=choice + 1),
                    tr(key="routers.total", n=route_count),
                )
            ],
        )

        if action == 0:
            move_router_route(router_id=router_id, index=choice, offset=-1)
            _reload_routes()
        elif action == 1:
            move_router_route(router_id=router_id, index=choice, offset=1)
            _reload_routes()
        elif action == 2 and route_count > 2:
            routes = list(router["routes"])
            del routes[choice]
            save_router(
                router_id=router_id,
                name=router["name"],
                routes=routes,
            )
            _reload_routes()


async def routers_interactive() -> None:
    """Open the router list and create action"""

    while True:
        routers = list_routers()
        items = [
            {
                "label": router["name"],
                "hint": " → ".join(
                    _route_title(route=route)[0] for route in router["routes"]
                ),
                "cols": [f"{get_router_balance(router_id=router['id']):g}$"],
            }
            for router in routers
        ]
        items.append(
            {
                "icon": "+",
                "icon_style": "accent",
                "role": "accent",
                "action": True,
                "label": tr(key="routers.create"),
                "hint": tr(key="routers.create_hint"),
            }
        )
        choice = await card_menu(items=items, title=tr(key="routers.title"))

        if choice is None:
            return

        if choice == len(routers):
            await _create_router()
        else:
            await _router_detail(router_id=routers[choice]["id"])