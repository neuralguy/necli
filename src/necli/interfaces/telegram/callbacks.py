from __future__ import annotations

import secrets
from copy import deepcopy
from functools import partial

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.shared.localization import LANG_DISPLAY, SUPPORTED_LANGS, Localization
from necli.interfaces.telegram.agent_settings import show_agents
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.credentials import add_key_flow, key_action_flow, show_keys
from necli.interfaces.telegram.integration_settings import show_integrations
from necli.interfaces.telegram.keyboards import (
    bot_commands,
    build_inline_keyboard,
    build_main_keyboard,
)
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.model_settings import show_autoprune, show_helpers
from necli.interfaces.telegram.models_menu import flow_model_filter, select_model, show_models
from necli.interfaces.telegram.parameters import (
    create_role_flow,
    edit_role_flow,
    flow_param_input,
    select_role_prompt,
    set_effort,
    show_effort,
    show_language_settings,
    show_params,
    show_role,
    show_role_prompt,
    show_settings,
    show_silent_settings,
    toggle_role,
)
from necli.interfaces.telegram.plugin_settings import show_plugins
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
    edit_oauth_proxy_flow,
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
    move_route,
    remove_route,
    rename_router_flow,
    router_decision_flow,
    router_guidance_flow,
    router_round_settings_flow,
    router_timeout_flow,
    select_router_mode,
    show_router_detail,
    show_routers,
    show_routes,
    toggle_router,
)
from necli.interfaces.telegram.sessions_menu import handle_session_callback
from necli.interfaces.telegram.settings_panel import SettingsPanel, run_settings_action
from necli.interfaces.telegram.skill_settings import show_skills
from necli.interfaces.telegram.status import (
    apply_mode,
    hard_stop,
    queue_telegram_action,
    show_mode,
    show_status,
)
from necli.interfaces.telegram.tool_settings import show_permissions, show_tools
from necli.interfaces.telegram.view_helpers import escape_html


async def _confirm_removal(*, cb, kind, target, identity, bridge, state, localization, text=None, confirm_label=None):
    """Bind a removal confirmation to a snapshot of its target"""
    token = secrets.token_hex(8)
    state.confirmation = (token, kind, target, deepcopy(identity))
    await bridge.edit_inline_message(callback_query=cb, text=text or localization.t(key="tgm.confirm_removal"), reply_markup=build_inline_keyboard(rows=[[(confirm_label or localization.t(key="tgm.confirm_btn"), f"confirm:yes:{token}"), (localization.t(key="tgm.cancel_btn"), f"confirm:no:{token}")]]))


async def route_callback(
    *,
    data: str,
    cb,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    services: FrontendServices,
    localization: Localization,
    poll: TelegramPollInteraction,
    user_prompts: UserPromptRepository,
    desktop_control: bool = False,
) -> None:
    """Dispatch a Telegram inline callback to its menu handler"""
    if data == "noop":
        return

    if data.startswith("taskv:"):
        await bridge.navigate_task_preview(data=data, callback_query=cb)
        return

    if data == "status:refresh":
        await show_status(services=services, bridge=bridge, projection=state.projection, localization=localization, message_id=cb.message.message_id)
        return

    if data in ("compress:confirm", "compress:cancel"):
        message_id = cb.message.message_id

        if message_id != state.compression_prompt_id:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        state.compression_prompt_id = None
        await bridge.answer_callback(callback_query=cb)

        if data == "compress:confirm":
            await bridge.edit_message_text_by_id(message_id=message_id, text=localization.t(key="tgm.compress_started"))
            action = "compress"

            if bridge.topics is not None:
                action = f"compress:{bridge.topics.thread.get()}"

            queue_telegram_action(action=action, placeholder_id=message_id, bridge=bridge)
        else:
            await bridge.delete_message(message_id=message_id)

        return

    if data.startswith("confirm:"):
        parts = data.split(":")
        pending = state.confirmation

        if len(parts) != 3 or pending is None or parts[2] != pending[0] or parts[1] not in ("yes", "no"):
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        state.confirmation = None
        _, kind, target, identity = pending

        if kind == "router":
            router = next((item for item in services.providers.routers() if item["id"] == target[0]), None)

            if router != identity:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            if parts[1] == "yes":
                await delete_router(cb=cb, router_id=target[0], services=services, bridge=bridge, state=state, localization=localization)
            else:
                await show_router_detail(cb=cb, router_id=target[0], services=services, bridge=bridge, state=state, localization=localization)
        elif kind == "model":
            provider_id, index = target
            defn = services.providers.get_provider(provider_id=provider_id)

            if defn is None or not 0 <= index < len(defn.models) or defn.models[index] != identity:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            if parts[1] == "yes":
                await delete_provider_model(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
            else:
                await show_provider_model_actions(cb=cb, provider_id=provider_id, index=index, services=services, bridge=bridge, state=state, localization=localization)
        elif kind == "role":
            prompts = user_prompts.list_user_prompts()

            if identity not in prompts:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            if parts[1] == "yes":
                user_prompts.delete_user_prompt(name=identity.name)
                await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
            else:
                await show_role_prompt(cb=cb, index=prompts.index(identity), services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        else:
            provider_id, index = target
            credentials = services.providers.credentials(provider_id=provider_id)

            if not 0 <= index < len(credentials) or credentials[index] != identity:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            action = "menu"

            if parts[1] == "yes":
                action = "delete"

            await key_action_flow(cb=cb, provider_id=provider_id, index=index, action=action, services=services, bridge=bridge, state=state, localization=localization)

        return

    state.confirmation = None

    if data.startswith("poll:"):
        state.spawn(coro=poll.handle_callback(data=data, callback_query=cb))
        return

    if data.startswith("sessions:"):
        await handle_session_callback(data=data, cb=cb, bridge=bridge, state=state, services=services, localization=localization)
        return

    runtime = services.runtime

    if data.startswith("cfginput:"):
        pending = state.pending

        if pending is not None and not pending.future.done() and data in pending.callbacks:
            pending.future.set_result(pending.callbacks[data])
            await bridge.answer_callback(callback_query=cb)
        else:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)

        return

    if data.startswith("cfg:"):
        action = state.settings_actions.get(data)

        if action is None:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
        elif data in state.settings_running:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.action_running"))
        else:
            state.settings_running.add(data)
            state.spawn(coro=run_settings_action(key=data, action=partial(action, cb=cb), bridge=bridge, localization=localization, state=state))
            await bridge.answer_callback(callback_query=cb)

        return

    if data.startswith("menu:"):
        state.settings_actions = {}
        pending = state.pending

        if pending is not None and not pending.future.done():
            pending.future.set_result(None)

    section = data.removeprefix("menu:")
    panels = {
        "helpers": show_helpers, "autoprune": show_autoprune, "tools": show_tools,
        "permissions": show_permissions, "skills": show_skills, "plugins": show_plugins, "agents": show_agents,
    }

    if data.startswith("menu:") and (section in panels or section in ("mcp", "lsp")):
        panel = SettingsPanel(cb=cb, bridge=bridge, state=state, localization=localization)

        if section in ("mcp", "lsp"):
            await show_integrations(panel=panel, services=services, kind=section)
        else:
            await panels[section](panel=panel, services=services)

        return

    if data in ("menu:settings", "menu:main"):
        await show_settings(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "menu:language":
        await show_language_settings(cb=cb, bridge=bridge, localization=localization)
        return

    if data.startswith("language:"):
        language = data.removeprefix("language:")

        if language not in SUPPORTED_LANGS:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        if language == localization.get_lang():
            await bridge.answer_callback(callback_query=cb)
            return

        localization.set_lang(lang=language)

        await bridge.answer_callback(callback_query=cb)
        await show_language_settings(cb=cb, bridge=bridge, localization=localization)
        threaded = bridge.topics is not None
        await bridge.send_immediate(
            text=localization.t(key="lang.changed", name=LANG_DISPLAY[language]),
            reply_markup=build_main_keyboard(localization=localization, desktop_control=desktop_control, threaded=threaded),
        )
        await bridge.set_bot_commands(commands=bot_commands(localization=localization, threaded=threaded))
        return

    if data in ("settings:silent", "silent:toggle", "silent:tools", "silent:answer"):
        if data == "silent:toggle":
            await bridge.set_silent_mode(enabled=not services.settings.get(key="telegram_silent_mode", default=False))
        elif data in ("silent:tools", "silent:answer"):
            bridge.set_silent_tool_dump(enabled=data == "silent:tools")

        await show_silent_settings(cb=cb, bridge=bridge, localization=localization)
        return

    if data == "menu:models":
        state.route_pick_for = None
        await show_models(cb=cb, page=0, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("mdl:"):
        await show_models(cb=cb, page=int(data.split(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "mdlfilter":

        if state.route_pick_for is None:
            state.spawn(coro=flow_model_filter(cb=cb, services=services, bridge=bridge, state=state, localization=localization))

        return

    if data == "mdlback":
        target = state.route_pick_for
        state.route_pick_for = None
        state.model_generation = ""

        if isinstance(target, str):
            await show_routes(cb=cb, router_id=target, services=services, bridge=bridge, state=state, localization=localization)
        else:
            await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("mdlsel:"):
        parts = data.split(":")
        purpose = "m"

        if state.route_pick_for is not None:
            purpose = "r"

        if len(parts) != 4 or parts[1] != purpose or parts[1] != state.model_purpose or parts[2] != state.model_generation or not parts[3].isdigit() or int(parts[3]) >= len(state.model_entries):
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        index = int(parts[3])

        if purpose == "r":
            state.model_generation = ""
            await append_selected_route(cb=cb, index=index, services=services, bridge=bridge, state=state, localization=localization)
        else:
            await select_model(cb=cb, index=index, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "menu:routers":
        await show_routers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtr:"):
        await show_routers(cb=cb, page=int(data.split(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "rtrfilter":
        state.spawn(coro=flow_router_filter(cb=cb, services=services, bridge=bridge, state=state, localization=localization))
        return

    if data == "rtradd":
        state.spawn(coro=create_router_flow(cb=cb, services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrsel:"):
        await show_router_detail(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rttgl:"):
        await toggle_router(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtrtime:"):
        state.spawn(coro=router_timeout_flow(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith(("rtrrounds:", "rtrdelay:")):
        prefix, router_id = data.split(":", 1)
        setting = "rounds"

        if prefix == "rtrdelay":
            setting = "round_delay_seconds"

        state.spawn(coro=router_round_settings_flow(cb=cb, router_id=router_id, setting=setting, services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrmode:"):
        state.spawn(coro=select_router_mode(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrdecision:"):
        state.spawn(coro=router_decision_flow(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrhint:"):
        state.spawn(coro=router_guidance_flow(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrmove:"):
        _, router_id, index, offset = data.split(":")
        await move_route(cb=cb, router_id=router_id, index=int(index), offset=int(offset), services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtren:"):
        state.spawn(coro=rename_router_flow(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("rtrdel:"):
        router_id = data.split(":", 1)[1]
        router = next((item for item in services.providers.routers() if item["id"] == router_id), None)

        if router is None:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        await _confirm_removal(cb=cb, kind="router", target=(router_id,), identity=router, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtroutes:"):
        await show_routes(cb=cb, router_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtrm:"):
        router_id, index = data.split(":", 2)[1:]
        await remove_route(cb=cb, router_id=router_id, index=int(index), services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("rtadd:"):
        await add_route_pick(cb=cb, target=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "menu:providers":
        await show_providers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("prv:"):
        await show_providers(cb=cb, page=int(data.split(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "prdadd":
        state.spawn(coro=add_provider_flow(cb=cb, services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("prdsel:"):
        await show_provider_detail(cb=cb, provider_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("prda:"):
        provider_id, action = data.split(":", 2)[1:]

        if action == "activate":
            await activate_provider(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        elif action == "edit":
            state.spawn(coro=edit_provider_flow(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization))
        elif action == "proxy":
            state.spawn(coro=edit_oauth_proxy_flow(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization))
        elif action == "cache":
            await toggle_prompt_cache(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        elif action == "streaming":
            await toggle_streaming(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        elif action == "delask":
            state.spawn(coro=delete_provider_flow(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization))

        return

    if data.startswith("prkadd:"):
        state.spawn(coro=add_key_flow(cb=cb, provider_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization))
        return

    if data.startswith("prka:"):
        provider_id, index, action = data.split(":", 3)[1:]

        if action in ("rename", "proxy", "balance", "rpm"):
            state.spawn(coro=key_action_flow(cb=cb, provider_id=provider_id, index=int(index), action=action, services=services, bridge=bridge, state=state, localization=localization))
            return

        if action == "delete":
            credentials = services.providers.credentials(provider_id=provider_id)

            if 0 <= int(index) < len(credentials):
                await _confirm_removal(cb=cb, kind="credential", target=(provider_id, int(index)), identity=credentials[int(index)], bridge=bridge, state=state, localization=localization)

            return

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
        await show_keys(cb=cb, provider_id=data.split(":", 1)[1], services=services, bridge=bridge, state=state, localization=localization)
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

    if data.startswith("prmdelask:"):
        provider_id, index = data.split(":")[1:]
        defn = services.providers.get_provider(provider_id=provider_id)

        if defn is not None and 0 <= int(index) < len(defn.models):
            await _confirm_removal(cb=cb, kind="model", target=(provider_id, int(index)), identity=defn.models[int(index)], bridge=bridge, state=state, localization=localization)

        return

    if data.startswith("prmdel:"):
        await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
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
        await show_params(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data in ("par:pro", "par:fast"):
        mode = data.removeprefix("par:")
        services.settings.set_value(key=mode, value=not services.settings.get(key=mode, default=False))
        runtime.invalidate_model()

        await show_params(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "par:effort":
        await show_effort(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data.startswith("pareff:"):
        value = data.split(":", 1)[1]

        if value == "-":
            value = ""

        await set_effort(cb=cb, value=value, services=services, bridge=bridge, state=state, localization=localization)
        return

    if data == "par:temp":
        state.spawn(coro=flow_param_input(cb=cb, parameter="temperature", services=services, bridge=bridge, state=state, localization=localization))
        return

    if data == "par:tokens":
        state.spawn(coro=flow_param_input(cb=cb, parameter="max_tokens", services=services, bridge=bridge, state=state, localization=localization))
        return

    if data == "menu:role":
        await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    if data == "role:toggle":
        await toggle_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    if data == "role:create":
        state.spawn(coro=create_role_flow(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts))
        return

    if data.startswith("role:view:"):
        await show_role_prompt(cb=cb, index=int(data.rsplit(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    if data.startswith("role:select:"):
        await select_role_prompt(cb=cb, index=int(data.rsplit(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    if data.startswith("role:edit:"):
        state.spawn(coro=edit_role_flow(cb=cb, index=int(data.rsplit(":", 1)[1]), services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts))
        return

    if data.startswith("role:delete:"):
        index = int(data.rsplit(":", 1)[1])
        prompts = user_prompts.list_user_prompts()

        if not 0 <= index < len(prompts):
            await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
            return

        prompt = prompts[index]
        await _confirm_removal(
            cb=cb, kind="role", target=(), identity=prompt, bridge=bridge, state=state, localization=localization,
            text=escape_html(value=localization.t(key="prompt.delete_q", name=prompt.name)),
            confirm_label=f"🗑 {localization.t(key='api.delete')}",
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

    if data.startswith("stop:hard:"):
        if data != f"stop:hard:{bridge.turn_generation}" or not bridge.agent_busy or state.stopped_generation == bridge.turn_generation:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
            return

        state.stopped_generation = bridge.turn_generation
        await hard_stop(cb=cb, runtime=runtime, bridge=bridge, localization=localization)
        return

    await bridge.answer_callback(
        callback_query=cb,
        text=localization.t(key="tgm.stale_menu"),
    )
