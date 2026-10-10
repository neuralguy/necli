from __future__ import annotations

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.credentials import add_key_flow, key_action_flow, show_keys
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.models_menu import flow_model_filter, select_model, show_models
from necli.interfaces.telegram.parameters import (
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
from necli.interfaces.telegram.poll import TelegramPollInteraction
from necli.interfaces.telegram.provider_models import (
    add_provider_model_flow,
    delete_provider_model,
    edit_provider_model_flow,
    show_provider_model_actions,
    show_provider_models,
)
from necli.interfaces.telegram.providers import (
    activate_provider,
    add_provider_flow,
    delete_provider_flow,
    edit_provider_flow,
    show_provider_detail,
    show_providers,
    toggle_prompt_cache,
    toggle_streaming,
)
from necli.interfaces.telegram.routers_menu import (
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
from necli.interfaces.telegram.status import apply_mode, hard_stop, show_mode
from necli.interfaces.telegram.subagent_views import TelegramSubagentViews


async def route_callback(
    *,
    data: str,
    cb,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    services: FrontendServices,
    localization: Localization,
    subagent_views: TelegramSubagentViews,
    poll: TelegramPollInteraction,
    user_prompts: UserPromptRepository,
) -> None:
    """Dispatch a Telegram inline callback to its menu handler"""
    if data == "noop":
        return

    if data == "menu:close":
        await cb.message.delete()
        return

    if data.startswith("poll:"):
        state.spawn(coro=poll.handle_callback(data=data, callback_query=cb))
        return

    runtime = services.runtime

    if data in ("menu:settings", "menu:main"):
        await show_settings(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data == "menu:models":
        state.route_pick_for = None
        await show_models(
            cb=cb, page=0, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data.startswith("mdl:"):
        await show_models(
            cb=cb,
            page=int(data.split(":", 1)[1]),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data == "mdlfilter":
        if state.route_pick_for is None:
            state.spawn(
                coro=flow_model_filter(
                    cb=cb, services=services, bridge=bridge, state=state, localization=localization
                )
            )

        return

    if data.startswith("mdlsel:"):
        index = int(data.split(":", 1)[1])

        if state.route_pick_for is not None:
            state.spawn(
                coro=append_selected_route(
                    cb=cb,
                    index=index,
                    services=services,
                    bridge=bridge,
                    state=state,
                    localization=localization,
                )
            )
        else:
            state.spawn(
                coro=select_model(
                    cb=cb,
                    index=index,
                    services=services,
                    bridge=bridge,
                    state=state,
                    localization=localization,
                )
            )

        return

    if data == "menu:routers":
        await show_routers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data.startswith("rtr:"):
        await show_routers(
            cb=cb,
            page=int(data.split(":", 1)[1]),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data == "rtrfilter":
        state.spawn(
            coro=flow_router_filter(
                cb=cb, services=services, bridge=bridge, state=state, localization=localization
            )
        )
        return

    if data == "rtradd":
        state.spawn(
            coro=create_router_flow(
                cb=cb, services=services, bridge=bridge, state=state, localization=localization
            )
        )
        return

    if data.startswith("rtrsel:"):
        await show_router_detail(
            cb=cb,
            router_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("rttgl:"):
        await toggle_router(
            cb=cb,
            router_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("rtrtime:"):
        state.spawn(
            coro=router_timeout_flow(
                cb=cb,
                router_id=data.split(":", 1)[1],
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("rtrmode:"):
        await toggle_router_parallel(
            cb=cb,
            router_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("rtren:"):
        state.spawn(
            coro=rename_router_flow(
                cb=cb,
                router_id=data.split(":", 1)[1],
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("rtrdel:"):
        state.spawn(
            coro=delete_router(
                cb=cb,
                router_id=data.split(":", 1)[1],
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("rtroutes:"):
        await show_routes(
            cb=cb,
            router_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("rtrm:"):
        router_id, index = data.split(":", 2)[1:]
        await remove_route(
            cb=cb,
            router_id=router_id,
            index=int(index),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("rtadd:"):
        await add_route_pick(
            cb=cb,
            target=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data == "menu:providers":
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data.startswith("prv:"):
        await show_providers(
            cb=cb,
            page=int(data.split(":", 1)[1]),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data == "prdadd":
        state.spawn(
            coro=add_provider_flow(
                cb=cb, services=services, bridge=bridge, state=state, localization=localization
            )
        )
        return

    if data.startswith("prdsel:"):
        await show_provider_detail(
            cb=cb,
            provider_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("prda:"):
        provider_id, action = data.split(":", 2)[1:]

        if action == "activate":
            await activate_provider(
                cb=cb,
                provider_id=provider_id,
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        elif action == "edit":
            state.spawn(
                coro=edit_provider_flow(
                    cb=cb,
                    provider_id=provider_id,
                    services=services,
                    bridge=bridge,
                    state=state,
                    localization=localization,
                )
            )
        elif action == "cache":
            await toggle_prompt_cache(
                cb=cb,
                provider_id=provider_id,
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        elif action == "streaming":
            await toggle_streaming(
                cb=cb,
                provider_id=provider_id,
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        elif action == "delask":
            state.spawn(
                coro=delete_provider_flow(
                    cb=cb,
                    provider_id=provider_id,
                    services=services,
                    bridge=bridge,
                    state=state,
                    localization=localization,
                )
            )

        return

    if data.startswith("prkadd:"):
        state.spawn(
            coro=add_key_flow(
                cb=cb,
                provider_id=data.split(":", 1)[1],
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("prka:"):
        provider_id, index, action = data.split(":", 3)[1:]
        await key_action_flow(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
            action=action,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("prk:"):
        await show_keys(
            cb=cb,
            provider_id=data.split(":", 1)[1],
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("prmedit:"):
        provider_id, index = data.split(":")[1:]
        state.spawn(
            coro=edit_provider_model_flow(
                cb=cb,
                provider_id=provider_id,
                index=int(index),
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("prmdel:"):
        provider_id, index = data.split(":")[1:]
        await delete_provider_model(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data.startswith("prmadd:"):
        state.spawn(
            coro=add_provider_model_flow(
                cb=cb,
                provider_id=data.split(":", 1)[1],
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data.startswith("prmsa:"):
        provider_id, index = data.split(":")[1:]
        await show_provider_model_actions(
            cb=cb,
            provider_id=provider_id,
            index=int(index),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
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
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data in ("menu:params", "menu:params_back"):
        await show_params(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data == "par:effort":
        await show_effort(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    if data.startswith("pareff:"):
        value = data.split(":", 1)[1]

        if value == "-":
            value = ""

        await set_effort(
            cb=cb,
            value=value,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if data == "par:temp":
        state.spawn(
            coro=flow_param_input(
                cb=cb,
                parameter="temperature",
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data == "par:tokens":
        state.spawn(
            coro=flow_param_input(
                cb=cb,
                parameter="max_tokens",
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
            )
        )
        return

    if data == "menu:role":
        await show_role(
            cb=cb,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
            user_prompts=user_prompts,
        )
        return

    if data == "role:toggle":
        await toggle_role(
            cb=cb,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
            user_prompts=user_prompts,
        )
        return

    if data == "role:create":
        state.spawn(
            coro=create_role_flow(
                cb=cb,
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
                user_prompts=user_prompts,
            )
        )
        return

    if data.startswith("role:view:"):
        await show_role_prompt(
            cb=cb,
            index=int(data.rsplit(":", 1)[1]),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
            user_prompts=user_prompts,
        )
        return

    if data.startswith("role:select:"):
        await select_role_prompt(
            cb=cb,
            index=int(data.rsplit(":", 1)[1]),
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
            user_prompts=user_prompts,
        )
        return

    if data.startswith("role:edit:"):
        state.spawn(
            coro=edit_role_flow(
                cb=cb,
                index=int(data.rsplit(":", 1)[1]),
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
                user_prompts=user_prompts,
            )
        )
        return

    if data.startswith("role:delete:"):
        state.spawn(
            coro=delete_role_flow(
                cb=cb,
                index=int(data.rsplit(":", 1)[1]),
                services=services,
                bridge=bridge,
                state=state,
                localization=localization,
                user_prompts=user_prompts,
            )
        )
        return

    if data.startswith("modeset:"):
        await apply_mode(
            cb=cb,
            runtime=runtime,
            new_mode=data.split(":", 1)[1],
            bridge=bridge,
            localization=localization,
        )
        return

    if data == "menu:mode":
        await show_mode(cb=cb, runtime=runtime, bridge=bridge, localization=localization)
        return

    if data == "stop:hard":
        await hard_stop(cb=cb, runtime=runtime, bridge=bridge, localization=localization)
        return

    if data.startswith("subv:"):
        await subagent_views.handle_callback(data=data, callback_query=cb)
        return

    await bridge.answer_callback(
        callback_query=cb,
        text=f"Unknown: {data}",
    )
