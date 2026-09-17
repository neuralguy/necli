"""Implement Telegram provider configuration menus

Functions:
    _providers_list: Lists configurable providers
    _normalize_type_input: Maps free-text provider type input to a canonical pair
    activate_model_runtime: Replaces the active provider conversation and restores session history
    show_providers: Displays providers
    _prompt_cache_enabled: Resolves prompt-cache state
    show_provider_detail: Displays provider actions
    refresh_active_session: Invalidates the active API session
    activate_provider: Activates a provider
    toggle_prompt_cache: Toggles provider prompt caching
    edit_provider_flow: Edits provider configuration
    delete_provider_flow: Deletes provider configuration
    add_provider_flow: Adds provider configuration
"""

from __future__ import annotations

import math

import config
from agent.conversation import ModelConversation
from apis.agent_adapter import (
    create_api_session,
    invalidate_api_llm,
    restore_api_session_history,
)
from apis.config import (
    add_api_config,
    get_api_credentials,
    remove_api_config,
    set_api_key,
    set_provider_prompt_cache,
)
from apis.registry import get_definition, list_providers, reload_providers
from config.i18n import t as _
from config.logger import logger
from telegram.bridge import get_bridge
from telegram.constants import BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE
from telegram.input import ask_value, input_sequence
from telegram.keyboards import back_row, build_inline_keyboard
from telegram.menu_helpers import clamp_page
from telegram.menu_state import MENU
from telegram.view_helpers import clip, escape_html


def _providers_list() -> list[dict]:
    """Return configurable providers excluding the built-in provider"""
    return [provider for provider in list_providers() if provider.get("type") != "chatgpt"]


def _normalize_type_input(raw: str) -> tuple[str, str] | None:
    """Map free-text provider type input to a canonical (type, api_format) pair"""
    value = (raw or "").strip().lower()

    if value in ("", "openai", "openai_compatible", "openai-compatible"):
        return "openai_compatible", "openai"

    if value == "anthropic":
        return "anthropic", "anthropic"

    return None


async def activate_model_runtime(
    provider_id: str,
    model_id: str,
    display_name: str,
) -> None:
    """Replace the active provider conversation and restore session history"""
    api_session = create_api_session(provider_id=provider_id, model_id=model_id)
    state = MENU.cli_state

    if state is not None:
        agent_run = state.agent_run

        if agent_run is not None:
            await agent_run.conversation.close()
            agent_run.replace_conversation(ModelConversation(session=api_session))

        restore_api_session_history(session=state.session)
        state.cur_model = display_name
        state.msg_num = state.session.message_count

    config.set_active_api(provider_id=provider_id)
    config.set_active_api_model(model_id=model_id)


async def show_providers(cb, page: int = 0) -> None:
    """Display a paginated provider list"""
    providers = _providers_list()
    active = config.get_active_api()
    total_pages = max(1, math.ceil(len(providers) / PAGINATED_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = providers[page * PAGINATED_PAGE_SIZE : (page + 1) * PAGINATED_PAGE_SIZE]

    rows = []

    for provider in chunk:
        marker = ""

        if provider["id"] == active:
            marker = " ●"
        rows.append(
            [
                (
                    clip(text=provider["name"], limit=BUTTON_LABEL_LIMIT) + marker,
                    f"prdsel:{provider['id']}",
                )
            ]
        )

    arrows: list = []

    if page > 0:
        arrows.append((_(key="tgm.prev"), f"prv:{page - 1}"))

    if page < total_pages - 1:
        arrows.append((_(key="tgm.next"), f"prv:{page + 1}"))

    if arrows:
        rows.append(arrows)
    rows.append([(_("tgm.add_btn"), "prdadd")])
    rows.append(back_row(target="menu:settings"))

    text = (
        f"🛰 <b>{_(key='tgm.providers_title')}</b>\n"
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · "
        f"{len(providers)}</i>"
    )
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


def _prompt_cache_enabled(defn) -> bool:
    """Resolve the prompt-cache setting for a provider definition"""
    enabled = defn.extra.get("prompt_cache", defn.type == "anthropic")

    if isinstance(enabled, str):
        enabled = {"on": True, "auto": None, "off": False}.get(
            enabled.lower(), defn.type == "anthropic"
        )

        if enabled is None:
            return any("claude" in model.id.lower() for model in defn.models)

    if not isinstance(enabled, bool):
        raise ValueError(f"Invalid prompt_cache value: {enabled!r}")

    return enabled


async def show_provider_detail(cb, provider_id: str) -> None:
    """Display provider details and configuration actions"""
    defn = get_definition(provider_id=provider_id)

    if defn is None:
        await show_providers(cb=cb)
        return

    active = config.get_active_api() == provider_id
    keys = get_api_credentials(provider_id=provider_id)
    cache_on = _prompt_cache_enabled(defn=defn)
    active_marker = ""

    if active:
        active_marker = "●"
    lines = [
        f"🛰 <b>{escape_html(value=defn.name)}</b> {active_marker}",
        f"<code>{escape_html(value=clip(text=defn.base_url, limit=60))}</code>",
        f"type: <code>{escape_html(value=defn.type)}</code> · models: {len(defn.models)}",
    ]
    rows = []

    if not active:
        rows.append([(_("tgm.pr_activate"), f"prda:{provider_id}:activate")])
    rows.append(
        [
            (_("tgm.pr_keys", n=len(keys)), f"prk:{provider_id}"),
            (_("tgm.pr_models", n=len(defn.models)), f"prms:{provider_id}"),
        ]
    )
    rows.append([(_("tgm.pr_edit"), f"prda:{provider_id}:edit")])
    cache_state = _(key="tgm.off")

    if cache_on:
        cache_state = _("tgm.on")
    rows.append([(_("tgm.pr_cache", state=cache_state), f"prda:{provider_id}:cache")])
    rows.append([(_("tgm.pr_delete"), f"prda:{provider_id}:delask")])
    rows.append(back_row(target="menu:providers"))
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


def refresh_active_session(provider_id: str) -> None:
    """Invalidate the active API session after provider changes"""

    if provider_id != config.get_active_api():
        return

    state = MENU.cli_state

    if state is None or state.agent_run is None:
        invalidate_api_llm()
        return

    with state.agent_run.conversation.activate():
        invalidate_api_llm()


async def activate_provider(cb, provider_id: str) -> None:
    """Activate a provider and its default model"""
    defn = get_definition(provider_id=provider_id)

    if defn is None:
        await show_providers(cb=cb)
        return

    model_id = defn.default_model

    if not model_id and defn.models:
        model_id = defn.models[0].id

    if not model_id:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="tgm.no_models"),
            show_alert=True,
        )
        return

    model = defn.get_model_info(model_id=model_id)
    display_name = model_id

    if model is not None:
        display_name = model.display_name

    try:
        await activate_model_runtime(
            provider_id=provider_id,
            model_id=model_id,
            display_name=display_name,
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"Telegram provider activation failed: {error}")
        await get_bridge().answer_callback(
            callback_query=cb,
            text=f"{_(key='common.error')}: {error}",
            show_alert=True,
        )
        return

    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.pr_activated", name=defn.name),
    )
    await show_provider_detail(cb=cb, provider_id=provider_id)


async def toggle_prompt_cache(cb, provider_id: str) -> None:
    """Toggle prompt caching for a provider"""
    defn = get_definition(provider_id=provider_id)

    if defn is not None:
        set_provider_prompt_cache(
            provider_id=provider_id,
            enabled=not _prompt_cache_enabled(defn=defn),
        )
        reload_providers()

    await show_provider_detail(cb=cb, provider_id=provider_id)


async def edit_provider_flow(cb, provider_id: str) -> None:
    """Read and update provider configuration"""
    defn = get_definition(provider_id=provider_id)

    if defn is None:
        await show_providers(cb=cb)
        return

    head = f"✏️ <b>{escape_html(value=defn.name)}</b>\n"
    answers = await input_sequence(
        prompts=[
            head + _(key="tgm.pr_name_hint"),
            head + _(key="tgm.pr_url_hint"),
            head + _(key="tgm.pr_type_hint"),
        ]
    )

    if answers is None:
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    name, base_url, provider_type = answers
    configured_name = name

    if name in ("-", ""):
        configured_name = defn.name

    configured_base_url = base_url

    if base_url in ("-", ""):
        configured_base_url = defn.base_url

    if provider_type in ("-", ""):
        wire = (defn.type, defn.api_format)
    else:
        wire = _normalize_type_input(raw=provider_type)

    if wire is None:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="api.type_invalid"),
            show_alert=True,
        )
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    configured_type, configured_format = wire

    if configured_format != defn.api_format and base_url in ("-", ""):
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="api.type_switch_url_warn"),
            show_alert=True,
        )
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    add_api_config(
        provider_id=provider_id,
        name=configured_name,
        base_url=configured_base_url,
        api_key="",
        provider_type=configured_type,
        api_format=configured_format,
        models=[
            {
                "id": m.id,
                "display_name": m.display_name,
                "context_window": m.context_window,
                "input_price": m.input_price,
                "output_price": m.output_price,
            }
            for m in defn.models
        ],
        default_model=defn.default_model,
        requires_auth=defn.requires_auth,
        auth_header=defn.auth_header,
        auth_prefix=defn.auth_prefix,
        max_retries=defn.max_retries,
        timeout=defn.timeout,
        proxy=defn.proxy,
        default_headers=defn.default_headers,
        extra=defn.extra,
    )
    reload_providers()
    refresh_active_session(provider_id=provider_id)
    await show_provider_detail(cb=cb, provider_id=provider_id)


async def delete_provider_flow(cb, provider_id: str) -> None:
    """Confirm and delete a provider configuration"""
    answer = await ask_value(
        hint_html=(
            f"🗑 <b>{_(key='tgm.pr_delete')}</b>\n"
            f"{_(key='tgm.pr_delete_hint')}:\n"
            f"<code>{escape_html(value=provider_id)}</code>"
        )
    )

    if answer is None:
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    if answer.strip() != provider_id:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="common.cancel"),
        )
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    if provider_id == config.get_active_api():
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="tgm.pr_delete_active"),
            show_alert=True,
        )
        await show_provider_detail(cb=cb, provider_id=provider_id)
        return

    remove_api_config(provider_id=provider_id)
    reload_providers()
    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.pr_deleted"),
    )
    await show_providers(cb=cb)


async def add_provider_flow(cb) -> None:
    """Read and create a provider configuration"""
    answers = await input_sequence(
        prompts=[
            f"➕ <b>{_(key='tgm.providers_title')}</b>\nid:",
            f"➕ <b>{_('tgm.providers_title')}</b>\nname:",
            f"➕ <b>{_('tgm.providers_title')}</b>\nbase_url:",
            f"➕ <b>{_('tgm.providers_title')}</b>\ntype (openai/anthropic):",
            f"➕ <b>{_('tgm.providers_title')}</b>\n{_('tgm.key_send_hint')}",
        ]
    )

    if answers is None:
        await show_providers(cb=cb)
        return

    provider_id, name, base_url, provider_type, key = answers

    if not provider_id or not base_url:
        await show_providers(cb=cb)
        return

    wire = _normalize_type_input(raw=provider_type)

    if wire is None:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="api.type_invalid"),
            show_alert=True,
        )
        await show_providers(cb=cb)
        return

    configured_type, configured_format = wire

    add_api_config(
        provider_id=provider_id,
        name=name or provider_id,
        base_url=base_url,
        api_key="",
        provider_type=configured_type,
        api_format=configured_format,
        models=[],
    )

    if key and key != "-":
        set_api_key(provider_id=provider_id, key=key.strip())

    reload_providers()
    await show_providers(cb=cb)
