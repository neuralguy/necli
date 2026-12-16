from __future__ import annotations

import math

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ProviderCommand
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import back_row, build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import clamp_page, filter_entries, show_inline_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.models_menu import show_models
from necli.interfaces.telegram.providers import activate_model_runtime
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _refresh_router_runtime(*, services: FrontendServices) -> None:
    """Reload providers and invalidate the active session"""
    services.providers.execute(command=ProviderCommand(provider_id="", action="reload"))
    services.runtime.invalidate_model()


def _routers_haystack(router: dict) -> str:
    """Return searchable router text"""
    return f"{router['name']} {router['id']}".casefold()


def _router_label(router: dict) -> str:
    """Render a router label with its state and route count"""
    mark = "🔴 "

    if router.get("enabled", True):
        mark = "🟢 "

    return mark + clip(text=f"{router['name']} ({len(router['routes'])})", limit=BUTTON_LABEL_LIMIT - 2)


def _route_title(*, route: dict, services: FrontendServices) -> str:
    """Return a readable provider and model route title"""
    provider = services.providers.get_provider(provider_id=route["provider_id"])
    name = route["model_id"]

    if provider is not None:
        model = next((item for item in provider.models if item.model_id == route["model_id"]), None)

        if model is not None:
            name = model.display_name

    return f"{route['provider_id']}:{name}"


async def show_routers(cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization, page: int = 0) -> None:
    """Display a paginated router list"""
    routers = filter_entries(entries=list(services.providers.routers()), query=state.router_filter, haystack_of=_routers_haystack)
    total_pages = max(1, math.ceil(len(routers) / MODEL_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = routers[page * MODEL_PAGE_SIZE : (page + 1) * MODEL_PAGE_SIZE]
    filter_label = localization.t(key="tgm.filter_btn")

    if state.router_filter:
        filter_label += f": {clip(text=state.router_filter, limit=12)}"

    rows = [[(filter_label, "rtrfilter"), (localization.t(key="tgm.add_btn"), "rtradd")]]

    for row_start in range(0, len(chunk), 2):
        row = []

        for index in range(row_start, min(row_start + 2, len(chunk))):
            row.append((_router_label(router=chunk[index]), f"rtrsel:{chunk[index]['id']}"))

        rows.append(row)

    arrows = []

    if page > 0:
        arrows.append((localization.t(key="tgm.prev"), f"rtr:{page - 1}"))

    if page < total_pages - 1:
        arrows.append((localization.t(key="tgm.next"), f"rtr:{page + 1}"))

    if arrows:
        rows.append(arrows)

    text = f"🔀 <b>{localization.t(key='tgm.routers_title')}</b>\n<i>{localization.t(key='tgm.page', i=page + 1, n=total_pages)} · {len(routers)}</i>"

    if state.router_filter:
        text += f"\n<i>{localization.t(key='tgm.filter_active', query=escape_html(value=state.router_filter))}</i>"

    text += f"\n\n{escape_html(value=localization.t(key='tgm.routers_guide'))}"
    await show_inline_menu(bridge=bridge, cb=cb, text=text, reply_markup=build_inline_keyboard(rows=rows))


async def show_router_detail(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Display router details and available actions"""
    router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

    if router is None:
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    balance = services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_balance"))
    enabled = router.get("enabled", True)
    marker = "●"

    if not enabled:
        marker = "○"

    balance_text = ""

    if balance:
        balance_text = f" · {balance:g}$"
    lines = [f"🔀 <b>{escape_html(value=router['name'])}</b> {marker}", f"<code>{escape_html(value=router_id)}</code>{balance_text}"]

    for route in router["routes"]:
        lines.append(f"  • {escape_html(value=_route_title(route=route, services=services))}")

    routes_label = localization.t(key="tgm.routes_title", name="").rstrip(" ·")
    toggle_key = "tgm.toggle_disable"

    if not enabled:
        toggle_key = "tgm.toggle_enable"

    mode_key = f"routers.{router['mode']}"

    timeout_label = localization.t(key="routers.timeout_off")

    if router.get("timeout_seconds") is not None:
        timeout_label = f"{router['timeout_seconds']:g} s"

    rows = [[(localization.t(key=toggle_key), f"rttgl:{router_id}"), (localization.t(key="tgm.rename_btn"), f"rtren:{router_id}")], [(clip(text=f"🔀 {routes_label}", limit=BUTTON_LABEL_LIMIT), f"rtroutes:{router_id}")], [(f"⏱️ {localization.t(key='routers.timeout')}: {timeout_label}", f"rtrtime:{router_id}")], [(f"🧩 {localization.t(key=mode_key)}", f"rtrmode:{router_id}")], [(localization.t(key="tgm.delete_btn"), f"rtrdel:{router_id}")], back_row(target="menu:routers", localization=localization)]

    if router["mode"] == "sequential":
        rows[-1:-1] = [
            [(f"{localization.t(key='routers.rounds')}: {router['rounds']}", f"rtrrounds:{router_id}")],
            [(f"{localization.t(key='routers.round_delay_seconds')}: {router['round_delay_seconds']:g} s", f"rtrdelay:{router_id}")],
        ]

    if router["mode"] == "automatic":
        lines.append(escape_html(value=localization.t(key="routers.strength_order")))
        decision_label = localization.t(key="routers.use_helper")

        if router["decision_route"] is not None:
            decision_label = _route_title(route=router["decision_route"], services=services)

        lines.append(f"{localization.t(key='routers.decision_model')}: {escape_html(value=decision_label)}")
        lines.append(escape_html(value=router["routing_hint"]))
        rows.insert(-1, [(f"🧠 {localization.t(key='routers.decision_model')}", f"rtrdecision:{router_id}")])
        rows.insert(-1, [(f"📝 {localization.t(key='routers.routing_hint')}", f"rtrhint:{router_id}")])

    await show_inline_menu(bridge=bridge, cb=cb, text="\n".join(lines), reply_markup=build_inline_keyboard(rows=rows))


async def show_routes(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Display and manage routes belonging to a router"""
    router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

    if router is None:
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    lines = [f"🔀 <b>{localization.t(key='tgm.routes_title', name=escape_html(value=router['name']))}</b>"]

    rows = []

    for index, route in enumerate(router["routes"]):
        title = _route_title(route=route, services=services)
        lines.append(f"  {index + 1}. {escape_html(value=title)}")

        if len(router["routes"]) > 1:
            rows.append([(f"🗑️ {clip(text=title, limit=BUTTON_LABEL_LIMIT - 3)}", f"rtrm:{router_id}:{index}")])

        if index > 0:
            rows.append([(f"⬆️ {localization.t(key='routers.move_up')}", f"rtrmove:{router_id}:{index}:-1")])

        if index + 1 < len(router["routes"]):
            rows.append([(f"⬇️ {localization.t(key='routers.move_down')}", f"rtrmove:{router_id}:{index}:1")])

    rows.append([(localization.t(key="tgm.add_btn"), f"rtadd:{router_id}")])
    rows.append(back_row(target=f"rtrsel:{router_id}", localization=localization))
    await bridge.edit_inline_message(callback_query=cb, text="\n".join(lines), reply_markup=build_inline_keyboard(rows=rows))


async def toggle_router(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Toggle router availability and refresh provider state"""
    router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

    if router is not None:
        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_enabled", values={"enabled": not router.get("enabled", True)}))
        _refresh_router_runtime(services=services)

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def rename_router_flow(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and apply a new router name"""
    raw = await ask_value(hint_html=f"<b>{localization.t(key='tgm.rename_btn')}</b>\n{localization.t(key='tgm.rename_hint')}", bridge=bridge, state=state, localization=localization)

    if raw is not None:
        cb = None
        value = raw.strip()
        router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

        if router is not None and value and value != "-":
            services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_save", values={"name": value, "routes": router["routes"]}))
            _refresh_router_runtime(services=services)

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def delete_router(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Delete a router and return to the router list"""
    active_provider = services.runtime.agent_run.model.provider_id
    active_model = services.runtime.agent_run.model.model_id
    active_capabilities = services.providers.capabilities(provider_id=active_provider)
    active_router = None

    if active_capabilities is not None and active_capabilities.composite:
        active_router = next((router for router in services.providers.routers() if router["id"] == active_model), None)

    if active_router is not None and active_router["id"] == router_id and active_router["routes"]:
        if services.runtime.turn_active:
            await bridge.send_immediate(text=localization.t(key="tgm.active_router_in_use"))
            return

        route = active_router["routes"][0]
        provider = services.providers.get_provider(provider_id=route["provider_id"])
        display_name = route["model_id"]

        if provider is not None:
            model = next((item for item in provider.models if item.model_id == route["model_id"]), None)

            if model is not None:
                display_name = model.display_name

        await activate_model_runtime(provider_id=route["provider_id"], model_id=route["model_id"], display_name=display_name, services=services)

    services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_remove"))
    _refresh_router_runtime(services=services)

    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.router_deleted"))
    await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)


async def router_timeout_flow(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and persist a router response deadline in seconds"""
    hint = localization.t(key="routers.timeout_hint")

    while True:
        raw = await ask_value(hint_html=hint, bridge=bridge, state=state, localization=localization)
        router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

        if raw is None or router is None:
            break

        cb = None

        try:
            timeout_seconds = None

            if raw.strip():
                timeout_seconds = float(raw)

            if timeout_seconds == 0:
                timeout_seconds = None

            services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_settings", values={"timeout_seconds": timeout_seconds}))
        except ValueError:
            hint = localization.t(key="routers.timeout_invalid")
            continue

        _refresh_router_runtime(services=services)
        break

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def router_round_settings_flow(cb, router_id: str, *, setting: str, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and persist the sequential round count or delay"""
    if setting == "rounds":
        parse = int
    else:
        parse = float

    hint = localization.t(key=f"routers.{setting}_hint")

    while True:
        router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

        if router is None or router["mode"] != "sequential":
            break

        raw = await ask_value(hint_html=hint, bridge=bridge, state=state, localization=localization)

        if raw is None:
            break

        cb = None

        try:
            services.providers.execute(command=ProviderCommand(
                provider_id=router_id, action="router_settings", values={setting: parse(raw)},
            ))
        except ValueError:
            hint = localization.t(key=f"routers.{setting}_invalid")
            continue

        _refresh_router_runtime(services=services)
        break

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def select_router_mode(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Select the router execution mode from an explicit menu"""
    modes = ("sequential", "parallel", "automatic")
    hint = "\n".join(f"{index + 1}. {localization.t(key=f'routers.{mode}')}" for index, mode in enumerate(modes))

    while True:
        raw = await ask_value(hint_html=hint, bridge=bridge, state=state, localization=localization)

        if raw is None:
            break

        cb = None

        if raw.strip() not in {"1", "2", "3"}:
            hint = f"{localization.t(key='routers.invalid_choice')}\n{hint}"
            continue

        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_settings", values={"mode": modes[int(raw.strip()) - 1]}))
        _refresh_router_runtime(services=services)
        break

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def router_guidance_flow(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Edit optional task-specific model selection guidance"""
    raw = await ask_value(hint_html=localization.t(key="routers.routing_hint_prompt"), bridge=bridge, state=state, localization=localization)

    if raw is not None:
        cb = None
        hint = raw.strip()

        if hint == "-":
            hint = ""

        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_settings", values={"routing_hint": hint}))
        _refresh_router_runtime(services=services)

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def router_decision_flow(cb, router_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Select a non-composite decision model or the dynamic helper default"""
    available = []

    for provider in services.providers.list_providers():
        if not provider.enabled or provider.descriptor.capabilities.composite:
            continue

        for model in provider.models:
            available.append({"provider_id": provider.descriptor.id, "model_id": model.model_id})

    labels = [localization.t(key="routers.decision_pick_prompt"), f"0. {localization.t(key='routers.use_helper')}"]
    labels.extend(f"{index + 1}. {escape_html(value=_route_title(route=route, services=services))}" for index, route in enumerate(available))
    hint = "\n".join(labels)

    while True:
        raw = await ask_value(hint_html=hint, bridge=bridge, state=state, localization=localization)

        if raw is None:
            break

        cb = None
        text = raw.strip()

        if not text.isdecimal() or not 0 <= int(text) <= len(available):
            hint = f"{localization.t(key='routers.invalid_choice')}\n{hint}"
            continue

        route = None

        if int(text):
            route = available[int(text) - 1]

        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_settings", values={"decision_route": route}))
        _refresh_router_runtime(services=services)
        break

    await show_router_detail(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def move_route(cb, router_id: str, index: int, offset: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Reorder router candidates by their relative strength"""
    services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_move", values={"index": index, "offset": offset}))
    _refresh_router_runtime(services=services)
    await show_routes(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def remove_route(cb, router_id: str, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Remove one route from a router"""
    router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

    if router is not None and len(router["routes"]) > 1 and 0 <= index < len(router["routes"]):
        routes = [route for route_index, route in enumerate(router["routes"]) if route_index != index]
        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_save", values={"name": router["name"], "routes": routes}))
        _refresh_router_runtime(services=services)

    await show_routes(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)


async def add_route_pick(cb, target: str | tuple[str, str], *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Open the model picker for adding a route entry"""
    state.route_pick_for = target
    await show_models(cb=cb, page=0, services=services, bridge=bridge, state=state, localization=localization)


async def append_selected_route(cb, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Append a selected model to a router"""
    target = state.route_pick_for
    state.route_pick_for = None

    if not target or not 0 <= index < len(state.model_entries):
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    provider_id, model = state.model_entries[index]
    route = {"provider_id": provider_id, "model_id": model.model_id}

    if isinstance(target, tuple) and target[0] == "new":
        used = {router["id"] for router in services.providers.routers()}
        sequence = 1

        while f"router-{sequence}" in used:
            sequence += 1

        router_id = f"router-{sequence}"
        services.providers.execute(command=ProviderCommand(provider_id=router_id, action="router_save", values={"name": str(target[1]), "routes": [route]}))
        _refresh_router_runtime(services=services)
        await show_routes(cb=cb, router_id=router_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    if not isinstance(target, str):
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    router = next((item for item in services.providers.routers() if item["id"] == target), None)

    if router is not None:
        services.providers.execute(command=ProviderCommand(provider_id=target, action="router_save", values={"name": router["name"], "routes": router["routes"] + [route]}))
        _refresh_router_runtime(services=services)
        await show_routes(cb=cb, router_id=target, services=services, bridge=bridge, state=state, localization=localization)
        return

    await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)


async def create_router_flow(cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read a router name and open route selection"""
    name = await ask_value(hint_html=f"➕ <b>{localization.t(key='tgm.routers_title')}</b>\n{localization.t(key='tgm.router_name_hint')}", bridge=bridge, state=state, localization=localization)

    if name is None or not name.strip():
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    await add_route_pick(cb=None, target=("new", name.strip()), services=services, bridge=bridge, state=state, localization=localization)


async def flow_router_filter(cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and apply a router filter from Telegram"""
    query = await ask_value(hint_html=f"<b>{localization.t(key='tgm.filter_btn')}</b>\n{localization.t(key='tgm.filter_hint')}", bridge=bridge, state=state, localization=localization)

    if query is not None:
        cb = None
        normalized_query = query.strip()
        state.router_filter = normalized_query

        if normalized_query.lower() in ("-", "off"):
            state.router_filter = ""

    await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization, page=0)
