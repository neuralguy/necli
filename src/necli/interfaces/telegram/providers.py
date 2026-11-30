from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import urlsplit

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ProviderCommand
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE
from necli.interfaces.telegram.input import InputAction, ask_value, input_sequence
from necli.interfaces.telegram.keyboards import back_row, build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import clamp_page, show_inline_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import clip, escape_html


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


async def request_model_switch(*, cb, provider_id: str, model_id: str, display_name: str, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization, render: Callable[[], Awaitable[None]]) -> None:
    """Accept the latest model choice and apply it at the next conversation boundary"""
    previous = state.model_switch

    if previous is not None and not previous.done():
        previous.cancel()

    if not services.runtime.turn_active:
        try:
            await activate_model_runtime(provider_id=provider_id, model_id=model_id, display_name=display_name, services=services)
        except Exception as error:
            state.diagnostics.record(level="warning", event_name="telegram_model_switch_failed", message=str(error), values={"exception": error})
            await bridge.answer_callback(callback_query=cb, text=f"{localization.t(key='common.error')}: {error}", show_alert=True)
        else:
            await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.model_chosen", name=display_name))
            await render()

        return

    async def apply() -> None:
        """Report the outcome of the queued switch without overwriting the current menu"""
        try:
            await activate_model_runtime(provider_id=provider_id, model_id=model_id, display_name=display_name, services=services)
        except Exception as error:
            state.diagnostics.record(level="warning", event_name="telegram_model_switch_failed", message=str(error), values={"exception": error})
            await bridge.send_immediate(text=escape_html(value=f"{localization.t(key='common.error')}: {error}"))
        else:
            await bridge.send_immediate(text=escape_html(value=localization.t(key="tgm.model_chosen", name=display_name)))

    state.model_switch = state.spawn(coro=apply())
    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.model_switch_pending"), show_alert=True)


async def show_providers(
    cb=None,
    page: int = 0,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display a paginated provider list in a new or existing message"""
    _ = localization.t
    providers = [
        provider
        for provider in services.providers.list_providers()
        if not provider.descriptor.capabilities.composite
    ]
    active = services.settings.get(key="active_api")
    total_pages = max(1, math.ceil(len(providers) / PAGINATED_PAGE_SIZE))
    page = clamp_page(page=page, total_pages=total_pages)
    chunk = providers[page * PAGINATED_PAGE_SIZE : (page + 1) * PAGINATED_PAGE_SIZE]

    buttons = []

    for provider in chunk:
        marker = ""

        if provider.descriptor.id == active:
            marker = " ●"

        buttons.append(
            (
                f"🛰️ {clip(text=provider.descriptor.name, limit=BUTTON_LABEL_LIMIT - 3)}{marker}",
                f"prdsel:{provider.descriptor.id}",
            )
        )

    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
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
        f"{len(providers)}</i>\n\n"
        f"{escape_html(value=_(key='tgm.providers_guide'))}"
    )
    await show_inline_menu(bridge=bridge, cb=cb, text=text, reply_markup=build_inline_keyboard(rows=rows))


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
        await show_providers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
        return

    active = services.settings.get(key="active_api") == provider_id
    capabilities = defn.descriptor.capabilities
    active_marker = ""

    if active:
        active_marker = "●"

    lines = [
        f"🛰 <b>{escape_html(value=defn.descriptor.name)}</b> {active_marker}",
        f"<code>{escape_html(value=clip(text=defn.base_url, limit=60))}</code>",
        f"{_(key='tgm.provider_type')}: <code>{escape_html(value=defn.configuration['type'])}</code> · {_(key='tgm.provider_models')}: {len(defn.models)}",
    ]
    can_activate = not active

    if capabilities.auth_kind == "oauth":
        auth_status_key = "api.chatgpt_not_connected"

        if defn.authenticated:
            auth_status_key = "api.chatgpt_connected"
        else:
            can_activate = False

        lines.append(_(key=auth_status_key))

    rows = []

    if can_activate:
        rows.append([(_(key="tgm.pr_activate"), f"prda:{provider_id}:activate")])

    model_row = [(_(key="tgm.pr_models", n=len(defn.models)), f"prms:{provider_id}")]

    if capabilities.configurable:
        keys = services.providers.credentials(provider_id=provider_id)
        model_row.insert(0, (_(key="tgm.pr_keys", n=len(keys)), f"prk:{provider_id}"))

    rows.append(model_row)

    if capabilities.auth_kind == "oauth":
        proxy_status = _(key="api.chatgpt_proxy_global")

        if defn.configuration.get("proxy"):
            proxy_status = _(key="api.chatgpt_proxy_custom")

        rows.append([(f"{_(key='api.chatgpt_proxy')}: {proxy_status}", f"prda:{provider_id}:proxy")])

    if capabilities.configurable:
        rows.append([(_(key="tgm.pr_edit"), f"prda:{provider_id}:edit")])
        cache_state = _(key="tgm.off")

        if defn.prompt_cache:
            cache_state = _(key="tgm.on")

        rows.append([(_(key="tgm.pr_cache", state=cache_state), f"prda:{provider_id}:cache")])

    streaming_state = _(key="tgm.off")

    if defn.streaming:
        streaming_state = _(key="tgm.on")

    rows.append([(_(key="tgm.pr_streaming", state=streaming_state), f"prda:{provider_id}:streaming")])

    if capabilities.configurable:
        rows.append([(_(key="tgm.pr_delete"), f"prda:{provider_id}:delask")])

    rows.append(back_row(target="menu:providers", localization=localization))
    await show_inline_menu(
        bridge=bridge,
        cb=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def activate_provider(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Activate a provider and its default model"""
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await bridge.answer_callback(callback_query=cb, text=_(key="tgm.stale_menu"), show_alert=True)
        return

    if defn.descriptor.capabilities.auth_kind == "oauth" and not defn.authenticated:
        await bridge.answer_callback(callback_query=cb, text=_(key="api.chatgpt_not_connected"), show_alert=True)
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

    await request_model_switch(
        cb=cb, provider_id=provider_id, model_id=model_id, display_name=display_name, services=services,
        bridge=bridge, state=state, localization=localization,
        render=partial(show_provider_detail, cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization),
    )


async def toggle_prompt_cache(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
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

    await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)


async def toggle_streaming(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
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

    await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)


async def edit_oauth_proxy_flow(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Set or clear the proxy for the selected OAuth account"""
    provider = services.providers.get_provider(provider_id=provider_id)

    if provider is None or provider.descriptor.capabilities.auth_kind != "oauth":
        await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    prompt = localization.t(key="tgm.oauth_proxy_prompt")
    hint = prompt

    while True:
        proxy = await ask_value(hint_html=escape_html(value=hint), bridge=bridge, state=state, localization=localization, inline=True)

        if proxy is None:
            break

        cb = None

        if proxy.casefold() == "off":
            proxy = ""

        if services.providers.get_provider(provider_id=provider_id) is None:
            break

        try:
            services.providers.update_provider(command=ProviderCommand(provider_id=provider_id, values={"proxy": proxy}))
        except ValueError:
            hint = f"{localization.t(key='proxy.invalid')}\n{prompt}"
        else:
            break

    await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)


async def edit_provider_flow(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Read and update provider configuration"""
    _ = localization.t
    _ = localization.t
    defn = services.providers.get_provider(provider_id=provider_id)

    if defn is None:
        await show_providers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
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
        ]
    )

    if answers is None:
        await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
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
        await bridge.send_immediate(text=escape_html(value=_(key="api.type_invalid")))
        await show_provider_detail(cb=None, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    if template is not None and template.changes_format_from(defn.configuration) and _is_unspecified_input(base_url):
        await bridge.send_immediate(text=escape_html(value=_(key="api.type_switch_url_warn")))
        await show_provider_detail(cb=None, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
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

    services.providers.execute(
        command=ProviderCommand(provider_id=provider_id, values=values)
    )
    await show_provider_detail(cb=None, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)


async def delete_provider_flow(cb, provider_id: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Confirm and delete a provider configuration"""
    _ = localization.t
    answer = await ask_value(
        bridge=bridge,
        state=state,
        localization=localization,
        hint_html=(
            f"<b>{_(key='tgm.pr_delete')}</b>\n"
            f"{_(key='tgm.pr_delete_hint')}:\n"
            f"<code>{escape_html(value=provider_id)}</code>"
        )
    )

    if answer is None:
        await show_provider_detail(cb=cb, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    if answer.strip() != provider_id:
        await bridge.send_immediate(text=escape_html(value=_(key="common.cancel")))
        await show_provider_detail(cb=None, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    removal = ProviderCommand(provider_id=provider_id, action="remove")
    if removal.deletes_active_provider(active_provider_id=services.settings.get(key="active_api")):
        await bridge.send_immediate(text=escape_html(value=_(key="tgm.pr_delete_active")))
        await show_provider_detail(cb=None, provider_id=provider_id, services=services, bridge=bridge, state=state, localization=localization)
        return

    services.providers.execute(command=removal)
    await bridge.send_immediate(text=escape_html(value=_(key="tgm.pr_deleted")))
    await show_providers(services=services, bridge=bridge, state=state, localization=localization)


def _is_provider_url(*, value: str) -> bool:
    """Recognize an HTTP endpoint or base URL"""
    try:
        url = urlsplit(url=value)
    except ValueError:
        return False

    return (
        url.scheme in ("http", "https")
        and bool(url.hostname)
        and not (url.query or url.fragment)
        and not any(character.isspace() for character in value)
    )


async def add_provider_flow(cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Collect a name, API format, URL and key before creating a provider"""
    _ = localization.t
    templates = {template.id: template for template in services.providers.templates() if template.format_label_key}
    format_choices = {key: f"🔌 {_(key=template.format_label_key)}" for key, template in templates.items()}
    heading = f"<b>{_(key='api.add_title')}</b>"
    steps = ("name", "format", "url", "key")
    answers: dict[str, str] = {}
    step_index = 0
    valid_url = True

    while 0 <= step_index < len(steps):
        step = steps[step_index]
        choices = None

        if step == "name":
            prompt = f"{_(key='api.field_name')}:"
        elif step == "format":
            prompt = f"{_(key='api.select_type')}:"
            choices = format_choices
        elif step == "url":
            template = templates[answers["format"]]
            hint_key = "tgm.pr_add_url_openai"

            if template.api_format == "anthropic":
                hint_key = "tgm.pr_add_url_anthropic"

            prompt = _(key=hint_key)

            if not valid_url:
                prompt = f"{_(key='tgm.pr_add_url_invalid')}\n{prompt}"
        else:
            prompt = _(key="tgm.key_send_hint")

        value = await ask_value(
            hint_html=f"{heading}\n{escape_html(value=prompt)}",
            bridge=bridge,
            state=state,
            localization=localization,
            inline=True,
            optional=step == "key",
            choices=choices,
            back_value=InputAction.BACK,
        )

        if value is None:
            break

        if value is InputAction.BACK:
            step_index -= 1
            valid_url = True
            continue

        if step == "name" and not value:
            continue

        if step == "url":
            valid_url = _is_provider_url(value=value)

            if not valid_url:
                continue

        answers[step] = value
        step_index += 1

    if step_index == len(steps):
        key = answers["key"]

        if key == "-":
            key = ""

        provider = await asyncio.to_thread(
            services.providers.create_custom_provider,
            name=answers["name"], template_id=answers["format"], base_url=answers["url"], api_key=key,
        )
        state.spawn(coro=asyncio.to_thread(services.providers.sync_models, provider_id=provider.descriptor.id))

        await show_providers(services=services, bridge=bridge, state=state, localization=localization)
        return

    await show_providers(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
