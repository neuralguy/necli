from __future__ import annotations

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ProviderCommand
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT
from necli.interfaces.telegram.input import ask_value, input_sequence
from necli.interfaces.telegram.keyboards import back_row, build_inline_keyboard
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.providers import refresh_active_session
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _mask_key(key: str) -> str:
    """Mask a credential while retaining a short identifying preview"""

    if len(key) <= 10:
        return "•" * len(key)

    return f"{key[:6]}…{key[-4:]}"


async def show_keys(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display credentials configured for a provider"""
    _ = localization.t
    credentials = services.providers.credentials(provider_id=provider_id)
    rows = []

    for i, item in enumerate(credentials):
        marker = ""

        if item.get("main"):
            marker = "★ "
        label = marker + clip(
            text=item.get("name") or _mask_key(key=item["key"]),
            limit=BUTTON_LABEL_LIMIT - 2,
        )
        rows.append([(label, f"prka:{provider_id}:{i}:menu")])

    rows.append([(_(key="tgm.key_add"), f"prkadd:{provider_id}")])
    rows.append(back_row(target=f"prdsel:{provider_id}", localization=localization))
    text = f"🔑 <b>{_(key='tgm.keys_title', name=escape_html(value=provider_id))}</b> · {len(credentials)}"
    await bridge.edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def _show_key_actions(
    cb,
    provider_id: str,
    index: int,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display actions for one provider credential"""
    _ = localization.t
    credentials = services.providers.credentials(provider_id=provider_id)

    if not 0 <= index < len(credentials):
        await show_keys(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    item = credentials[index]
    rpm = float(item.get("rpm") or 0)
    balance = float(item.get("balance") or 0)
    key_label = f"🔑 <b>{escape_html(value=item.get('name') or _mask_key(key=item['key']))}</b>"

    if item.get("main"):
        key_label += " ★"

    balance_line = f"{balance:g}$ · {rpm:g} rpm"

    if item.get("proxy"):
        balance_line += f" · {escape_html(value=item.get('proxy'))}"

    lines = [
        key_label,
        f"<code>{escape_html(value=_mask_key(key=item['key']))}</code>",
        balance_line,
    ]
    rows = [
        [(_(key="tgm.key_make_main"), f"prka:{provider_id}:{index}:main")],
        [
            (_(key="tgm.key_rename"), f"prka:{provider_id}:{index}:rename"),
            (_(key="tgm.key_proxy"), f"prka:{provider_id}:{index}:proxy"),
        ],
        [
            (_(key="tgm.key_balance"), f"prka:{provider_id}:{index}:balance"),
            (_(key="tgm.key_rpm"), f"prka:{provider_id}:{index}:rpm"),
        ],
        [(_(key="tgm.key_show"), f"prka:{provider_id}:{index}:show")],
        [(_(key="tgm.key_delete"), f"prka:{provider_id}:{index}:delete")],
        back_row(target=f"prk:{provider_id}", localization=localization),
    ]
    await bridge.edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def add_key_flow(
    cb,
    provider_id: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Read and store a new provider credential"""
    _ = localization.t
    answers = await input_sequence(
        bridge=bridge,
        state=state,
        localization=localization,
        prompts=[
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_send_hint')}",
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_name_hint')}",
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_proxy_hint')}",
        ],
    )

    if answers is None:
        await show_keys(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    key, clean_name, clean_proxy = answers

    if not key:
        await show_keys(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if clean_proxy in ("-", "off"):
        clean_proxy = ""

    if clean_name in ("-", "off"):
        clean_name = ""

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="credential_add",
            values={"api_key": key, "proxy": clean_proxy, "name": clean_name},
        )
    )
    await refresh_active_session(services=services)
    await show_keys(
        cb=cb,
        provider_id=provider_id,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )


async def key_action_flow(
    cb,
    provider_id: str,
    index: int,
    action: str,
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Apply an action to one provider credential"""

    if action == "menu":
        await _show_key_actions(
            cb=cb,
            provider_id=provider_id,
            index=index,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    _ = localization.t
    credentials = services.providers.credentials(provider_id=provider_id)

    if not 0 <= index < len(credentials):
        await show_keys(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if action == "main":
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="credential_main",
                values={"index": index},
            )
        )
        await refresh_active_session(services=services)
        await _show_key_actions(
            cb=cb,
            provider_id=provider_id,
            index=index,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    if action == "show":
        await bridge.answer_callback(
            callback_query=cb,
            text=credentials[index]["key"],
            show_alert=True,
        )
        return

    if action == "delete":
        services.providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="credential_remove",
                values={"index": index},
            )
        )
        await refresh_active_session(services=services)
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="tgm.key_deleted"),
        )
        await show_keys(
            cb=cb,
            provider_id=provider_id,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    hints = {
        "rename": _(key="tgm.key_name_hint"),
        "proxy": _(key="tgm.key_proxy_hint"),
        "balance": _(key="tgm.balance_hint"),
        "rpm": _(key="tgm.rpm_hint"),
    }
    raw = await ask_value(
        bridge=bridge,
        state=state,
        localization=localization,
        hint_html=f"🔑 <b>{hints[action]}</b>",
    )

    if raw is None:
        await _show_key_actions(
            cb=cb,
            provider_id=provider_id,
            index=index,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    value = raw.strip()
    cancelled = value.lower() in ("-", "off")

    try:
        replacement = ""

        if not cancelled:
            replacement = value

        updates = {"index": index}

        if action == "rename":
            updates["name"] = replacement
        elif action == "proxy":
            updates["proxy"] = replacement
        elif action == "balance":
            balance = 0.0

            if not cancelled:
                balance = float(value.replace(",", "."))

            updates["balance"] = balance
        elif action == "rpm":
            rpm = 0.0

            if not cancelled:
                rpm = float(value)

            updates["rpm"] = rpm
    except ValueError:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="params.invalid_number"),
            show_alert=True,
        )
        await _show_key_actions(
            cb=cb,
            provider_id=provider_id,
            index=index,
            services=services,
            bridge=bridge,
            state=state,
            localization=localization,
        )
        return

    services.providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="credential_update",
            values=updates,
        )
    )
    await refresh_active_session(services=services)
    await _show_key_actions(
        cb=cb,
        provider_id=provider_id,
        index=index,
        services=services,
        bridge=bridge,
        state=state,
        localization=localization,
    )
