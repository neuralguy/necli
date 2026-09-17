"""Implement Telegram provider credential menus

Functions:
    _mask_key: Masks a provider credential
    show_keys: Displays provider credentials
    _show_key_actions: Displays credential actions
    add_key_flow: Adds a provider credential
    key_action_flow: Applies a credential action
"""

from __future__ import annotations

from apis.config import (
    add_api_credential,
    get_api_credentials,
    remove_api_credential,
    set_api_credential_balance,
    set_api_credential_name,
    set_api_credential_rpm,
    set_main_api_credential,
    update_api_credential_proxy,
)
from apis.registry import reload_providers
from config.i18n import t as _
from telegram.bridge import get_bridge
from telegram.constants import BUTTON_LABEL_LIMIT
from telegram.input import ask_value, input_sequence
from telegram.keyboards import back_row, build_inline_keyboard
from telegram.providers import refresh_active_session
from telegram.view_helpers import clip, escape_html


def _mask_key(key: str) -> str:
    """Mask a credential while retaining a short identifying preview"""

    if len(key) <= 10:
        return "•" * len(key)

    return f"{key[:6]}…{key[-4:]}"


async def show_keys(cb, provider_id: str) -> None:
    """Display credentials configured for a provider"""
    credentials = get_api_credentials(provider_id=provider_id)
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

    rows.append([(_("tgm.key_add"), f"prkadd:{provider_id}")])
    rows.append(back_row(target=f"prdsel:{provider_id}"))
    text = f"🔑 <b>{_(key='tgm.keys_title', name=escape_html(value=provider_id))}</b> · {len(credentials)}"
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def _show_key_actions(cb, provider_id: str, index: int) -> None:
    """Display actions for one provider credential"""
    credentials = get_api_credentials(provider_id=provider_id)

    if not 0 <= index < len(credentials):
        await show_keys(cb=cb, provider_id=provider_id)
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
        [(_("tgm.key_make_main"), f"prka:{provider_id}:{index}:main")],
        [
            (_("tgm.key_rename"), f"prka:{provider_id}:{index}:rename"),
            (_("tgm.key_proxy"), f"prka:{provider_id}:{index}:proxy"),
        ],
        [
            (_("tgm.key_balance"), f"prka:{provider_id}:{index}:balance"),
            (_("tgm.key_rpm"), f"prka:{provider_id}:{index}:rpm"),
        ],
        [(_("tgm.key_show"), f"prka:{provider_id}:{index}:show")],
        [(_("tgm.key_delete"), f"prka:{provider_id}:{index}:delete")],
        back_row(target=f"prk:{provider_id}"),
    ]
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text="\n".join(lines),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def add_key_flow(cb, provider_id: str) -> None:
    """Read and store a new provider credential"""
    answers = await input_sequence(
        prompts=[
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_send_hint')}",
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_name_hint')}",
            f"🔑 <b>{_(key='tgm.key_add')}</b>\n{_(key='tgm.key_proxy_hint')}",
        ]
    )

    if answers is None:
        await show_keys(cb=cb, provider_id=provider_id)
        return

    key, clean_name, clean_proxy = answers

    if not key:
        await show_keys(cb=cb, provider_id=provider_id)
        return

    if clean_proxy in ("-", "off"):
        clean_proxy = ""

    if clean_name in ("-", "off"):
        clean_name = ""

    add_api_credential(
        provider_id=provider_id,
        api_key=key,
        proxy=clean_proxy,
        name=clean_name,
    )
    reload_providers()
    refresh_active_session(provider_id=provider_id)
    await show_keys(cb=cb, provider_id=provider_id)


async def key_action_flow(cb, provider_id: str, index: int, action: str) -> None:
    """Apply an action to one provider credential"""
    bridge = get_bridge()

    if action == "menu":
        await _show_key_actions(cb=cb, provider_id=provider_id, index=index)
        return

    credentials = get_api_credentials(provider_id=provider_id)

    if not 0 <= index < len(credentials):
        await show_keys(cb=cb, provider_id=provider_id)
        return

    if action == "main":
        set_main_api_credential(provider_id=provider_id, index=index)
        reload_providers()
        refresh_active_session(provider_id=provider_id)
        await _show_key_actions(cb=cb, provider_id=provider_id, index=index)
        return

    if action == "show":
        await bridge.answer_callback(
            callback_query=cb,
            text=credentials[index]["key"],
            show_alert=True,
        )
        return

    if action == "delete":
        remove_api_credential(provider_id=provider_id, index=index)
        reload_providers()
        refresh_active_session(provider_id=provider_id)
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="tgm.key_deleted"),
        )
        await show_keys(cb=cb, provider_id=provider_id)
        return

    hints = {
        "rename": _(key="tgm.key_name_hint"),
        "proxy": _(key="tgm.key_proxy_hint"),
        "balance": _(key="tgm.balance_hint"),
        "rpm": _(key="tgm.rpm_hint"),
    }
    raw = await ask_value(hint_html=f"🔑 <b>{hints[action]}</b>")

    if raw is None:
        await _show_key_actions(cb=cb, provider_id=provider_id, index=index)
        return

    value = raw.strip()
    cancelled = value.lower() in ("-", "off")

    try:
        replacement = ""

        if not cancelled:
            replacement = value

        if action == "rename":
            set_api_credential_name(
                provider_id=provider_id,
                index=index,
                name=replacement,
            )
        elif action == "proxy":
            update_api_credential_proxy(
                provider_id=provider_id,
                index=index,
                proxy=replacement,
            )
        elif action == "balance":
            balance = 0.0

            if not cancelled:
                balance = float(value.replace(",", "."))

            set_api_credential_balance(
                provider_id=provider_id,
                index=index,
                balance=balance,
            )
        elif action == "rpm":
            rpm = 0.0

            if not cancelled:
                rpm = float(value)

            set_api_credential_rpm(
                provider_id=provider_id,
                index=index,
                rpm=rpm,
            )
    except ValueError:
        await bridge.answer_callback(
            callback_query=cb,
            text=_(key="params.invalid_number"),
            show_alert=True,
        )
        await _show_key_actions(cb=cb, provider_id=provider_id, index=index)
        return

    reload_providers()
    refresh_active_session(provider_id=provider_id)
    await _show_key_actions(cb=cb, provider_id=provider_id, index=index)
