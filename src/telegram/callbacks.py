"""Dispatch Telegram inline callbacks to thematic menu handlers

Functions:
    route_callback - Dispatches inline callback data to the appropriate menu handler
"""

from __future__ import annotations

from telegram.bridge import get_bridge
from telegram.credentials import add_key_flow, key_action_flow, show_keys
from telegram.menu_state import MENU, spawn
from telegram.models_menu import flow_model_filter, select_model, show_models
from telegram.parameters import (
    create_role_flow,
    delete_role_flow,
    edit_role_flow,
    flow_param_input,
    select_role_prompt,
    set_effort,
    show_effort,
    show_params,
    show_role,
    show_role_prompt,
    show_settings,
    toggle_role,
)
from telegram.provider_models import (
    add_provider_model_flow,
    delete_provider_model,
    edit_provider_model_flow,
    show_provider_model_actions,
    show_provider_models,
)
from telegram.providers import (
    activate_provider,
    add_provider_flow,
    delete_provider_flow,
    edit_provider_flow,
    show_provider_detail,
    show_providers,
    toggle_prompt_cache,
)
from telegram.routers_menu import (
    add_route_pick,
    append_selected_route,
    create_router_flow,
    delete_router,
    flow_router_filter,
    remove_route,
    rename_router_flow,
    router_timeout_flow,
    show_router_detail,
    show_routers,
    show_routes,
    toggle_router,
    toggle_router_parallel,
)
from telegram.status import apply_mode, hard_stop, show_mode
from telegram.subagent_views import handle_callback


async def route_callback(data: str, cb) -> None:
    """Dispatch a Telegram inline callback to its menu handler"""
    bridge = get_bridge()
    state = MENU.cli_state

    if data == "noop":
        return

    if data == "menu:close":
        await cb.message.delete()
        return

    if data in ("menu:settings", "menu:main"):
        await show_settings(cb=cb)
        return

    if data == "menu:models":
        MENU.route_pick_for = None
        await show_models(cb=cb, page=0)
        return

    if data.startswith("mdl:"):
        await show_models(cb=cb, page=int(data.split(":", 1)[1]))
        return

    if data == "mdlfilter":

        if MENU.route_pick_for is None:
            spawn(coro=flow_model_filter(cb=cb))

        return

    if data.startswith("mdlsel:"):
        index = int(data.split(":", 1)[1])

        if MENU.route_pick_for is not None:
            spawn(coro=append_selected_route(cb=cb, index=index))
        else:
            spawn(coro=select_model(cb=cb, index=index))

        return

    if data == "menu:routers":
        await show_routers(cb=cb)
        return

    if data.startswith("rtr:"):
        await show_routers(cb=cb, page=int(data.split(":", 1)[1]))
        return

    if data == "rtrfilter":
        spawn(coro=flow_router_filter(cb=cb))
        return

    if data == "rtradd":
        spawn(coro=create_router_flow(cb=cb))
        return

    if data.startswith("rtrsel:"):
        await show_router_detail(cb=cb, router_id=data.split(":", 1)[1])
        return

    if data.startswith("rttgl:"):
        await toggle_router(cb=cb, router_id=data.split(":", 1)[1])
        return

    if data.startswith("rtrtime:"):
        spawn(coro=router_timeout_flow(cb=cb, router_id=data.split(":", 1)[1]))
        return

    if data.startswith("rtrmode:"):
        await toggle_router_parallel(cb=cb, router_id=data.split(":", 1)[1])
        return

    if data.startswith("rtren:"):
        spawn(coro=rename_router_flow(cb=cb, router_id=data.split(":", 1)[1]))
        return

    if data.startswith("rtrdel:"):
        spawn(coro=delete_router(cb=cb, router_id=data.split(":", 1)[1]))
        return

    if data.startswith("rtroutes:"):
        await show_routes(cb=cb, router_id=data.split(":", 1)[1])
        return

    if data.startswith("rtrm:"):
        router_id, index = data.split(":", 2)[1:]
        await remove_route(cb=cb, router_id=router_id, index=int(index))
        return

    if data.startswith("rtadd:"):
        await add_route_pick(cb=cb, target=data.split(":", 1)[1])
        return

    if data == "menu:providers":
        await show_providers(cb=cb)
        return

    if data.startswith("prv:"):
        await show_providers(cb=cb, page=int(data.split(":", 1)[1]))
        return

    if data == "prdadd":
        spawn(coro=add_provider_flow(cb=cb))
        return

    if data.startswith("prdsel:"):
        await show_provider_detail(cb=cb, provider_id=data.split(":", 1)[1])
        return

    if data.startswith("prda:"):
        provider_id, action = data.split(":", 2)[1:]

        if action == "activate":
            await activate_provider(cb=cb, provider_id=provider_id)
        elif action == "edit":
            spawn(coro=edit_provider_flow(cb=cb, provider_id=provider_id))
        elif action == "cache":
            await toggle_prompt_cache(cb=cb, provider_id=provider_id)
        elif action == "delask":
            spawn(coro=delete_provider_flow(cb=cb, provider_id=provider_id))

        return

    if data.startswith("prkadd:"):
        spawn(coro=add_key_flow(cb=cb, provider_id=data.split(":", 1)[1]))
        return

    if data.startswith("prka:"):
        provider_id, index, action = data.split(":", 3)[1:]
        await key_action_flow(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
            action=action,
        )
        return

    if data.startswith("prk:"):
        await show_keys(cb=cb, provider_id=data.split(":", 1)[1])
        return

    if data.startswith("prmedit:"):
        provider_id, index = data.split(":")[1:]
        spawn(
            coro=edit_provider_model_flow(
                cb=cb,
                provider_id=provider_id,
                index=int(index),
            )
        )
        return

    if data.startswith("prmdel:"):
        provider_id, index = data.split(":")[1:]
        await delete_provider_model(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
        )
        return

    if data.startswith("prmadd:"):
        spawn(
            coro=add_provider_model_flow(
                cb=cb,
                provider_id=data.split(":", 1)[1],
            )
        )
        return

    if data.startswith("prmsa:"):
        provider_id, index = data.split(":")[1:]
        await show_provider_model_actions(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
        )
        return

    if data.startswith("prms:"):
        parts = data.split(":")
        page = 0

        if len(parts) > 2:
            page = int(parts[2])

        await show_provider_models(
            cb=cb,
            provider_id=parts[1],
            page=page,
        )
        return

    if data in ("menu:params", "menu:params_back"):
        await show_params(cb=cb)
        return

    if data == "par:effort":
        await show_effort(cb=cb)
        return

    if data.startswith("pareff:"):
        value = data.split(":", 1)[1]

        if value == "-":
            value = ""

        await set_effort(cb=cb, value=value)
        return

    if data == "par:temp":
        spawn(coro=flow_param_input(cb=cb, parameter="temperature"))
        return

    if data == "par:tokens":
        spawn(coro=flow_param_input(cb=cb, parameter="max_tokens"))
        return

    if data == "menu:role":
        await show_role(cb=cb)
        return

    if data == "role:toggle":
        await toggle_role(cb=cb)
        return

    if data == "role:create":
        spawn(coro=create_role_flow(cb=cb))
        return

    if data.startswith("role:view:"):
        await show_role_prompt(cb=cb, index=int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("role:select:"):
        await select_role_prompt(cb=cb, index=int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("role:edit:"):
        spawn(coro=edit_role_flow(cb=cb, index=int(data.rsplit(":", 1)[1])))
        return

    if data.startswith("role:delete:"):
        spawn(coro=delete_role_flow(cb=cb, index=int(data.rsplit(":", 1)[1])))
        return

    if data.startswith("modeset:"):
        await apply_mode(
            cb=cb,
            state=state,
            new_mode=data.split(":", 1)[1],
        )
        return

    if data == "menu:mode":
        await show_mode(cb=cb, state=state)
        return

    if data == "stop:hard":
        await hard_stop(cb=cb)
        return

    if data.startswith("subv:"):
        await handle_callback(data=data, cb=cb)
        return

    await bridge.answer_callback(
        callback_query=cb,
        text=f"Unknown: {data}",
    )
