"""Implement Telegram router management menus

Functions:
    _refresh_router_runtime: Reloads providers and invalidates the active session
    _routers_haystack: Builds searchable router text
    _router_label: Renders a router button label
    show_routers: Displays routers
    _route_title: Renders a route title
    show_router_detail: Displays router details
    show_routes: Displays router routes
    toggle_router: Toggles router availability
    rename_router_flow: Renames a router
    delete_router: Deletes a router
    router_timeout_flow - Reads and persists the response timer
    toggle_router_parallel - Toggles concurrent router requests
    remove_route: Removes a route
    add_route_pick: Opens route model selection
    append_selected_route: Appends a selected model to a route
    create_router_flow: Creates a router
    flow_router_filter: Reads and applies a router filter
"""

from __future__ import annotations

import math

import config
from apis.agent_adapter import invalidate_api_llm
from apis.config import (
    get_router,
    get_router_balance,
    list_routers,
    remove_router,
    save_router,
    set_router_enabled,
    set_router_settings,
)
from apis.registry import get_definition, reload_providers
from config.i18n import t as _
from telegram.bridge import get_bridge
from telegram.constants import BUTTON_LABEL_LIMIT, MODEL_PAGE_SIZE
from telegram.input import ask_value
from telegram.keyboards import back_row, build_inline_keyboard
from telegram.menu_helpers import clamp_page, filter_entries
from telegram.menu_state import MENU
from telegram.models_menu import show_models
from telegram.view_helpers import clip, escape_html


def _refresh_router_runtime() -> None:
    """Reload providers and invalidate the active session"""
    reload_providers()
    state = MENU.cli_state

    if state is None or state.agent_run is None:
        invalidate_api_llm()
        return

    with state.agent_run.conversation.activate():
        invalidate_api_llm()


def _routers_haystack(router: dict) -> str:
    """Return searchable router text"""
    return f"{router['name']} {router['id']}".casefold()


def _router_label(router: dict) -> str:
    """Render a router label with its state and route count"""
    mark = "○ "

    if router.get("enabled", True):
        mark = "● "

    return mark + clip(
        text=f"{router['name']} ({len(router['routes'])})",
        limit=BUTTON_LABEL_LIMIT - 2,
    )


async def show_routers(cb, page: int = 0) -> None:
    """Display a paginated router list"""
    routers = filter_entries(
        entries=list_routers(),
        query=MENU.router_filter,
        haystack_of=_routers_haystack,
    )
    total_pages = max(1, math.ceil(len(routers) / MODEL_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = routers[page * MODEL_PAGE_SIZE : (page + 1) * MODEL_PAGE_SIZE]

    filter_label = _(key="tgm.filter_btn")

    if MENU.router_filter:
        filter_label += f": {clip(text=MENU.router_filter, limit=12)}"

    rows = [[(filter_label, "rtrfilter"), (_(key="tgm.add_btn"), "rtradd")]]

    for row_start in range(0, len(chunk), 2):
        row = []

        for index in range(row_start, min(row_start + 2, len(chunk))):
            row.append(
                (
                    _router_label(router=chunk[index]),
                    f"rtrsel:{chunk[index]['id']}",
                )
            )
        rows.append(row)

    arrows: list = []

    if page > 0:
        arrows.append((_(key="tgm.prev"), f"rtr:{page - 1}"))

    if page < total_pages - 1:
        arrows.append((_(key="tgm.next"), f"rtr:{page + 1}"))

    if arrows:
        rows.append(arrows)

    text = (
        f"🔀 <b>{_(key='tgm.routers_title')}</b>\n"
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · "
        f"{len(routers)}</i>"
    )

    if MENU.router_filter:
        text += f"\n<i>{_(key='tgm.filter_active', query=escape_html(value=MENU.router_filter))}</i>"

    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


def _route_title(route: dict) -> str:
    """Return a readable provider and model route title"""
    definition = get_definition(provider_id=route["provider_id"])
    model = None

    if definition is not None:
        model = definition.get_model_info(model_id=route["model_id"])

    name = route["model_id"]

    if model is not None:
        name = model.display_name

    return f"{route['provider_id']}:{name}"


async def show_router_detail(cb, router_id: str) -> None:
    """Display router details and available actions"""
    router = get_router(router_id=router_id)

    if router is None:
        await show_routers(cb=cb)
        return

    balance = get_router_balance(router_id=router_id)
    enabled = router.get("enabled", True)
    marker = "●"

    if not enabled:
        marker = "○"

    balance_text = ""

    if balance:
        balance_text = f" · {balance:g}$"

    lines = [
        f"🔀 <b>{escape_html(value=router['name'])}</b> {marker}",
        f"<code>{escape_html(value=router_id)}</code>{balance_text}",
    ]

    for route in router["routes"]:
        lines.append(f"  • {escape_html(value=_route_title(route=route))}")
    routes_label = _("tgm.routes_title", name="").rstrip(" ·")
    toggle_key = "tgm.toggle_disable"

    if not enabled:
        toggle_key = "tgm.toggle_enable"

    mode_key = "routers.sequential"

    if router.get("parallel", False):
        mode_key = "routers.parallel"

    timeout_label = _(key="routers.timeout_off")

    if router.get("timeout_seconds") is not None:
        timeout_label = f"{router['timeout_seconds']:g} s"

    rows = [
        [
            (
                _(toggle_key),
                f"rttgl:{router_id}",
            ),
            (_("tgm.rename_btn"), f"rtren:{router_id}"),
        ],
        [(clip(text=routes_label, limit=BUTTON_LABEL_LIMIT), f"rtroutes:{router_id}")],
        [(f"{_(key='routers.timeout')}: {timeout_label}", f"rtrtime:{router_id}")],
        [(_(key=mode_key), f"rtrmode:{router_id}")],
        [(_("tgm.delete_btn"), f"rtrdel:{router_id}")],
        back_row(target="menu:routers"),
    ]
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def show_routes(cb, router_id: str) -> None:
    """Display and manage routes belonging to a router"""
    router = get_router(router_id=router_id)

    if router is None:
        await show_routers(cb=cb)
        return

    lines = [f"🔀 <b>{_(key='tgm.routes_title', name=escape_html(value=router['name']))}</b>"]

    if len(router["routes"]) < 2:
        lines.append(f"<i>{_('tgm.needs_two_routes')}</i>")
    rows = []

    for index, route in enumerate(router["routes"]):
        title = _route_title(route=route)
        lines.append(f"  {index + 1}. {escape_html(value=title)}")

        if len(router["routes"]) > 1:
            rows.append(
                [
                    (
                        f"✕ {clip(text=title, limit=BUTTON_LABEL_LIMIT - 2)}",
                        f"rtrm:{router_id}:{index}",
                    )
                ]
            )
    rows.append([(_("tgm.add_btn"), f"rtadd:{router_id}")])
    rows.append(back_row(target=f"rtrsel:{router_id}"))
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def toggle_router(cb, router_id: str) -> None:
    """Toggle router availability and refresh provider state"""
    router = get_router(router_id=router_id)

    if router is not None:
        set_router_enabled(
            router_id=router_id,
            enabled=not router.get("enabled", True),
        )
        _refresh_router_runtime()

    await show_router_detail(cb=cb, router_id=router_id)


async def rename_router_flow(cb, router_id: str) -> None:
    """Read and apply a new router name"""
    raw = await ask_value(
        hint_html=(f"✏️ <b>{_(key='tgm.rename_btn')}</b>\n{_(key='tgm.rename_hint')}")
    )

    if raw is not None:
        value = raw.strip()
        router = get_router(router_id=router_id)

        if router is not None and value and value != "-":
            save_router(
                router_id=router_id,
                name=value,
                routes=router["routes"],
            )
            _refresh_router_runtime()

    await show_router_detail(cb=cb, router_id=router_id)


async def delete_router(cb, router_id: str) -> None:
    """Delete a router and return to the router list"""
    router = get_router(router_id=router_id)
    remove_router(router_id=router_id)

    if (
        router is not None
        and config.get_active_api() == "routers"
        and config.get_active_api_model() == router_id
    ):
        config.set_active_api(provider_id=router["routes"][0]["provider_id"])
        config.set_active_api_model(model_id=router["routes"][0]["model_id"])

    _refresh_router_runtime()
    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.router_deleted"),
    )
    await show_routers(cb=cb)


async def router_timeout_flow(cb, router_id: str) -> None:
    """Read and persist a router response deadline in seconds"""
    hint = _(key="routers.timeout_hint")

    while True:
        raw = await ask_value(hint_html=hint)
        router = get_router(router_id=router_id)

        if raw is None or router is None:
            break

        try:
            timeout_seconds = None

            if raw.strip():
                timeout_seconds = float(raw)

                if timeout_seconds == 0:
                    timeout_seconds = None

            set_router_settings(
                router_id=router_id, timeout_seconds=timeout_seconds,
                parallel=router.get("parallel", False),
            )
        except ValueError:
            hint = _(key="routers.timeout_invalid")
            continue

        _refresh_router_runtime()
        break

    await show_router_detail(cb=cb, router_id=router_id)


async def toggle_router_parallel(cb, router_id: str) -> None:
    """Toggle simultaneous requests for a router"""
    router = get_router(router_id=router_id)

    if router is not None:
        set_router_settings(
            router_id=router_id, timeout_seconds=router.get("timeout_seconds"),
            parallel=not router.get("parallel", False),
        )
        _refresh_router_runtime()

    await show_router_detail(cb=cb, router_id=router_id)


async def remove_route(cb, router_id: str, index: int) -> None:
    """Remove one route from a router"""
    router = get_router(router_id=router_id)

    if router is not None and len(router["routes"]) > 1 and 0 <= index < len(router["routes"]):
        routes = [
            route
            for route_index, route in enumerate(router["routes"])
            if route_index != index
        ]
        save_router(
            router_id=router_id,
            name=router["name"],
            routes=routes,
        )
        _refresh_router_runtime()

    await show_routes(cb=cb, router_id=router_id)


async def add_route_pick(
    cb,
    target: str | tuple[str, str],
) -> None:
    """Open the model picker for adding a route entry"""
    MENU.route_pick_for = target
    await show_models(cb=cb, page=0)


async def append_selected_route(cb, index: int) -> None:
    """Append a selected model to a router"""
    target = MENU.route_pick_for
    MENU.route_pick_for = None

    if not target or not 0 <= index < len(MENU.model_entries):
        await show_routers(cb=cb)
        return

    provider_id, model = MENU.model_entries[index]
    route = {"provider_id": provider_id, "model_id": model.id}

    if isinstance(target, tuple) and target[0] == "new":
        name = str(target[1])
        used = {router["id"] for router in list_routers()}
        sequence = 1

        while f"router-{sequence}" in used:
            sequence += 1

        router_id = f"router-{sequence}"
        save_router(router_id=router_id, name=name, routes=[route])
        _refresh_router_runtime()
        await show_routes(cb=cb, router_id=router_id)
        return

    if not isinstance(target, str):
        await show_routers(cb=cb)
        return

    router = get_router(router_id=target)

    if router is not None:
        routes = router["routes"] + [route]
        save_router(
            router_id=target,
            name=router["name"],
            routes=routes,
        )
        _refresh_router_runtime()
        await show_routes(cb=cb, router_id=target)
        return

    await show_routers(cb=cb)


async def create_router_flow(cb) -> None:
    """Read a router name and open route selection"""
    name = await ask_value(
        hint_html=(f"➕ <b>{_(key='tgm.routers_title')}</b>\n{_(key='tgm.router_name_hint')}")
    )

    normalized_name = ""

    if name is not None:
        normalized_name = name.strip()

    if not normalized_name:
        await show_routers(cb=cb)
        return

    await add_route_pick(cb=cb, target=("new", normalized_name))


async def flow_router_filter(cb) -> None:
    """Read and apply a router filter from Telegram"""
    query = await ask_value(
        hint_html=(f"🔍 <b>{_(key='tgm.filter_btn')}</b>\n{_(key='tgm.filter_hint')}")
    )

    if query is None:
        await show_routers(cb=cb)
        return

    normalized_query = query.strip()

    if normalized_query.lower() in ("-", "off"):
        MENU.router_filter = ""
    else:
        MENU.router_filter = normalized_query

    await show_routers(cb=cb, page=0)
