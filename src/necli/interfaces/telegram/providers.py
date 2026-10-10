from __future__ import annotations

import math

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ProviderCommand
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE
from necli.interfaces.telegram.input import ask_value, input_sequence
from necli.interfaces.telegram.keyboards import back_row, build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import clamp_page
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _providers_list(*, providers):
    """Return providers whose capabilities allow configuration"""
    return [
        provider
        for provider in providers.list_providers()
        if provider.descriptor.capabilities.configurable
    ]


def _is_unspecified_input(value: str) -> bool:
    """Recognize Telegram's keep-current value in provider edit forms."""
    return value in ("-", "")


def _template_for_input(raw: str, *, providers):
    """Find a provider template matching its displayed name or format"""
    value = raw.strip().casefold()
    templates = [template for template in providers.templates() if template.format_label_key]

    for template in templates:
        labels = (template.id, template.name, template.provider_type, template.api_format)

        if value in (label.casefold() for label in labels):
            return template

    normalized = "".join(character for character in value if character.isalnum())

    for template in templates:
        labels = (template.id, template.name, template.provider_type, template.api_format)

        if normalized in (
            "".join(character for character in label.casefold() if character.isalnum())
            for label in labels
        ):
            return template

    return None


async def activate_model_runtime(
    provider_id: str,
    model_id: str,
    display_name: str,
    *,
    services: FrontendServices,
) -> None:
    """Activate a provider model through the frontend runtime"""
    await services.runtime.activate_model(
        provider_id=provider_id,
        model_id=model_id,
        display_name=display_name,
    )
    services.settings.set_value(key="active_api", value=provider_id)
    services.settings.set_value(key="active_api_model", value=model_id)


async def show_providers(
    cb,
    page: int = 0,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display a paginated provider list"""
    _ = localization.t
    providers = _providers_list(providers=services.providers)
    active = services.settings.get(key="active_api")
    total_pages = max(1, math.ceil(len(providers) / PAGINATED_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = providers[page * PAGINATED_PAGE_SIZE : (page + 1) * PAGINATED_PAGE_SIZE]

    rows = []

    for provider in chunk:
        marker = ""

        if provider.descriptor.id == active:
            marker = " ●"
        rows.append(
            [
                (
                    clip(text=provider.descriptor.name, limit=BUTTON_LABEL_LIMIT) + marker,
                    f"prdsel:{provider.descriptor.id}",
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
    rows.append([(_(key="tgm.add_btn"), "prdadd")])
    rows.append(back_row(target="menu:settings", localization=localization))

    text = (
        f"🛰 <b>{_(key='tgm.providers_title')}</b>\n"
        f"<i>{_(key='tgm.page', i=page + 1, n=total_pages)} · "
        f"{len(providers)}</i>"
    )
    await bridge.edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def show_provider_detail(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display provider details and configuration actions"""
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    active = services.settings.get(key="active_api") == provider_id
    keys = services.providers.credentials(provider_id=provider_id)
    cache_on = defn.prompt_cache
    streaming_on = defn.streaming
    active_marker = ""

    if active:
        active_marker = "●"
    lines = [
        f"🛰 <b>{escape_html(value=defn.descriptor.name)}</b> {active_marker}",
        f"<code>{escape_html(value=clip(text=defn.base_url, limit=60))}</code>",
        f"type: <code>{escape_html(value=defn.configuration['type'])}</code> · models: {len(defn.models)}",
    ]
    rows = []

    if not active:
        rows.append([(_(key="tgm.pr_activate"), f"prda:{provider_id}:activate")])
    rows.append(
        [
            (_(key="tgm.pr_keys", n=len(keys)), f"prk:{provider_id}"),
            (_(key="tgm.pr_models", n=len(defn.models)), f"prms:{provider_id}"),
        ]
    )
    rows.append([(_(key="tgm.pr_edit"), f"prda:{provider_id}:edit")])
    cache_state = _(key="tgm.off")

    if cache_on:
        cache_state = _(key="tgm.on")
    rows.append([(_(key="tgm.pr_cache", state=cache_state), f"prda:{provider_id}:cache")])
    streaming_state = _(key="tgm.off")

    if streaming_on:
        streaming_state = _(key="tgm.on")
    rows.append(
        [(_(key="tgm.pr_streaming", state=streaming_state), f"prda:{provider_id}:streaming")]
    )
    rows.append([(_(key="tgm.pr_delete"), f"prda:{provider_id}:delask")])
    rows.append(back_row(target="menu:providers", localization=localization))
    await bridge.edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def refresh_active_session(*, services: FrontendServices) -> None:
    """Refresh the active model after provider changes"""
    await services.runtime.refresh_active_model()


async def activate_provider(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Activate a provider and its default model"""
    _ = localization.t
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    model_id = defn.default_model

    if not model_id and defn.models:
        model_id = defn.models[0].model_id

    if not model_id:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="tgm.no_models"),
            show_alert=True,
        )
        return

    model = next((item for item in defn.models if item.model_id == model_id), None)
    display_name = model_id

    if model is not None:
        display_name = model.display_name

    try:
        await activate_model_runtime(
            provider_id=provider_id,
            model_id=model_id,
            display_name=display_name,
            services=services,
        )
    except Exception as error:
        await bridge.answer_callback(
            callback_query=cb,
            text=f"{_(key='common.error')}: {error}",
            show_alert=True,
        )
        return

    await bridge.answer_callback(
        callback_query=cb,
        text=_(key="tgm.pr_activated", name=defn.descriptor.name),
    )
    await show_provider_detail(
        cb=cb,
        provider_id=provider_id,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )


async def toggle_prompt_cache(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Toggle prompt caching for a provider"""
    _ = localization.t
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is not None:
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="prompt_cache",
                values={"enabled": not defn.prompt_cache},
            )
        )

    await show_provider_detail(
        cb=cb,
        provider_id=provider_id,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )


async def toggle_streaming(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Toggle response streaming for a provider"""
    _ = localization.t
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is not None:
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="streaming",
                values={"enabled": not defn.streaming},
            )
        )
        await refresh_active_session(services=services)

    await show_provider_detail(
        cb=cb,
        provider_id=provider_id,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )


async def edit_provider_flow(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Read and update provider configuration"""
    _ = localization.t
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    head = f"✏️ <b>{escape_html(value=defn.descriptor.name)}</b>\n"
    answers = await input_sequence(
        bridge=bridge,
        state=state,
        localization=localization,
        prompts=[
            head + _(key="tgm.pr_name_hint"),
            head + _(key="tgm.pr_url_hint"),
            head + _(key="tgm.pr_type_hint"),
        ],
    )

    if answers is None:
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    name, base_url, provider_type = answers
    configured_name = name

    if _is_unspecified_input(name):
        configured_name = defn.descriptor.name

    configured_base_url = base_url

    if _is_unspecified_input(base_url):
        configured_base_url = defn.base_url

    template = None

    if not _is_unspecified_input(provider_type):
        template = _template_for_input(raw=provider_type, providers=services.providers)

    if not _is_unspecified_input(provider_type) and template is None:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="api.type_invalid"),
            show_alert=True,
        )
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if (
        template is not None
        and template.changes_format_from(defn.configuration)
        and _is_unspecified_input(base_url)
    ):
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="api.type_switch_url_warn"),
            show_alert=True,
        )
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    values = dict(defn.configuration)
    values.pop("id")
    provider_type = values.pop("type")
    values.pop("api_key", None)
    values["provider_type"] = provider_type
    values["name"] = configured_name
    values["base_url"] = configured_base_url

    if template is not None:
        values["provider_type"] = template.provider_type
        values["api_format"] = template.api_format

    services.providers.execute(command=ProviderCommand(provider_id=provider_id, values=values))
    await refresh_active_session(services=services)
    await show_provider_detail(
        cb=cb,
        provider_id=provider_id,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )


async def delete_provider_flow(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Confirm and delete a provider configuration"""
    _ = localization.t
    answer = await ask_value(
        bridge=bridge,
        state=state,
        localization=localization,
        hint_html=(
            f"🗑 <b>{_(key='tgm.pr_delete')}</b>\n"
            f"{_(key='tgm.pr_delete_hint')}:\n"
            f"<code>{escape_html(value=provider_id)}</code>"
        ),
    )

    if answer is None:
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if answer.strip() != provider_id:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="common.cancel"),
        )
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    removal = ProviderCommand(provider_id=provider_id, action="remove")
    if removal.deletes_active_provider(active_provider_id=services.settings.get(key="active_api")):
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="tgm.pr_delete_active"),
            show_alert=True,
        )
        await show_provider_detail(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    services.providers.execute(command=removal)
    await bridge.answer_callback(
        callback_query=cb,
        text=_(key="tgm.pr_deleted"),
    )
    await show_providers(
        cb=cb, services=services, bridge=bridge, state=state, localization=localization
    )


async def add_provider_flow(
    cb,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Read and create a provider configuration"""
    _ = localization.t
    answers = await input_sequence(
        bridge=bridge,
        state=state,
        localization=localization,
        prompts=[
            f"➕ <b>{_(key='tgm.providers_title')}</b>\nid:",
            f"➕ <b>{_(key='tgm.providers_title')}</b>\nname:",
            f"➕ <b>{_(key='tgm.providers_title')}</b>\nbase_url:",
            f"➕ <b>{_(key='tgm.providers_title')}</b>\ntype (openai/anthropic):",
            f"➕ <b>{_(key='tgm.providers_title')}</b>\n{_(key='tgm.key_send_hint')}",
        ],
    )

    if answers is None:
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    provider_id, name, base_url, provider_type, key = answers

    if not provider_id or not base_url:
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    template = _template_for_input(raw=provider_type, providers=services.providers)

    if template is None:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="api.type_invalid"),
            show_alert=True,
        )
        await show_providers(
            cb=cb, services=services, bridge=bridge, state=state, localization=localization
        )
        return

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="template_create",
            values={
                "template_id": template.id,
                "name": name or template.name or provider_id,
                **template.defaults,
                "base_url": base_url or template.base_url,
                "models": [],
            },
        )
    )

    if key and key != "-":
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="api_key",
                values={"key": key.strip()},
            )
        )
    await show_providers(
        cb=cb, services=services, bridge=bridge, state=state, localization=localization
    )
