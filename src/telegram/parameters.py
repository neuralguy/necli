"""Implement Telegram generation parameter and role settings menus

Constants:
    _EFFORT_VALUES - Defines supported reasoning effort values

Functions:
    _fmt_temp - Formats a temperature value
    _fmt_effort - Formats a reasoning effort value
    show_params - Displays generation parameters
    show_effort - Displays reasoning effort choices
    set_effort - Stores a reasoning effort value
    _set_param - Validates and stores one numeric generation parameter
    flow_param_input - Reads one numeric generation parameter
    _role_preview - Renders one saved role prompt preview
    show_role - Displays the saved role prompt library
    show_role_prompt - Displays actions for one saved role prompt
    toggle_role - Toggles custom role prompts
    select_role_prompt - Selects a saved role prompt
    edit_role_flow - Edits a saved role prompt
    create_role_flow - Creates a named role prompt
    delete_role_flow - Confirms and deletes a saved role prompt
    show_settings - Displays the root settings menu
"""

from __future__ import annotations

import config
from apis.agent_adapter import invalidate_api_llm
from config.atomic import atomic_write_text
from config.i18n import t as _
from prompts.user import (
    create_user_prompt,
    delete_user_prompt,
    list_user_prompts,
    select_user_prompt,
)
from telegram.bridge import get_bridge
from telegram.constants import BUTTON_LABEL_LIMIT
from telegram.input import ask_value
from telegram.keyboards import back_row, build_inline_keyboard
from telegram.view_helpers import clip, escape_html

_EFFORT_VALUES = ("", "low", "medium", "high", "xhigh", "max")


def _fmt_temp(v) -> str:
    """Format a temperature value for display"""

    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return _("params.default_provider")
    return f"{float(v):.2f}"


def _fmt_effort(v: str) -> str:
    """Format a reasoning-effort value for display"""
    return {
        "low": _("params.effort_low"),
        "medium": _("params.effort_medium"),
        "high": _("params.effort_high"),
        "xhigh": _("params.effort_xhigh"),
        "max": _("params.effort_max"),
    }.get(v, _("params.effort_default"))


async def show_params(cb) -> None:
    """Display generation parameter controls"""
    temp = config.get(key="temperature")
    max_tok = int(config.get(key="max_tokens", default=0) or 0)
    effort = str(config.get(key="reasoning_effort", default="") or "")
    token_value = max_tok

    if not token_value:
        token_value = _("params.default_provider")
    rows = [
        [
            (
                clip(
                    text=f"{_('tgm.par_effort')}: {_fmt_effort(v=effort)}",
                    limit=BUTTON_LABEL_LIMIT,
                ),
                "par:effort",
            )
        ],
        [
            (
                clip(
                    text=f"{_('tgm.par_temp')}: {_fmt_temp(v=temp)}",
                    limit=BUTTON_LABEL_LIMIT,
                ),
                "par:temp",
            )
        ],
        [
            (
                clip(
                    text=f"{_('tgm.par_tokens')}: {token_value}",
                    limit=BUTTON_LABEL_LIMIT,
                ),
                "par:tokens",
            )
        ],
        back_row(target="menu:settings"),
    ]
    text = (
        f"🎚 <b>{_('tgm.params_title')}</b>\n"
        f"effort={_fmt_effort(v=effort)} · temp={_fmt_temp(v=temp)} · "
        f"max_tokens={max_tok or '—'}"
    )
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def show_effort(cb) -> None:
    """Display reasoning-effort choices"""
    current = str(config.get(key="reasoning_effort", default="") or "")
    rows = []

    for value in _EFFORT_VALUES:
        marker = ""

        if value == current:
            marker = "● "
        rows.append(
            [
                (
                    marker
                    + clip(
                        text=_fmt_effort(v=value),
                        limit=BUTTON_LABEL_LIMIT - 2,
                    ),
                    f"pareff:{value or '-'}",
                )
            ]
        )

    rows.append(back_row(target="menu:params"))
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=(
            f"🎚 <b>{_('tgm.par_effort')}</b>\n"
            f"<i>{_('tgm.current', value=_fmt_effort(v=current))}</i>"
        ),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def set_effort(cb, value: str) -> None:
    """Store and display a reasoning effort value"""

    if value not in _EFFORT_VALUES:
        await get_bridge().answer_callback(
            callback_query=cb,
            text="Unknown reasoning effort",
            show_alert=True,
        )
        return

    config.set_value(key="reasoning_effort", value=value)
    invalidate_api_llm()
    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(
            "tgm.saved",
            **{"key": "effort", "value": _fmt_effort(v=value)},
        ),
    )
    await show_params(cb=cb)


async def _set_param(cb, parameter: str, raw: str) -> None:
    """Validate, store, and display one numeric generation parameter"""
    normalized = raw.strip().lower()
    reset_requested = not normalized or normalized in ("off", "-", "x", "none")
    error = None

    if reset_requested:
        if parameter == "temperature":
            value = None
        elif parameter == "max_tokens":
            value = 0
        else:
            raise ValueError(f"Unknown generation parameter: {parameter}")
    elif parameter == "temperature":
        try:
            value = float(normalized.replace(",", "."))
        except ValueError:
            error = _("params.invalid_number")
            value = None
        else:
            if not 0 <= value <= 2:
                error = _("params.out_of_range_temp")
    elif parameter == "max_tokens":
        try:
            value = int(normalized)
        except ValueError:
            error = _("params.invalid_int")
            value = 0
        else:
            if not 0 <= value <= 200000:
                error = _("params.out_of_range_max")
    else:
        raise ValueError(f"Unknown generation parameter: {parameter}")

    if error is not None:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=error,
            show_alert=True,
        )
        await show_params(cb=cb)
        return

    config.set_value(key=parameter, value=value)
    invalidate_api_llm()

    if value in (None, 0):
        shown = _("params.default_provider")
    else:
        shown = value

    await get_bridge().answer_callback(
        callback_query=cb,
        text=_("tgm.saved", **{"key": parameter, "value": shown}),
    )
    await show_params(cb=cb)


async def flow_param_input(cb, parameter: str) -> None:
    """Read and apply one numeric generation parameter"""
    hints = {
        "temperature": _("tgm.temp_hint"),
        "max_tokens": _("tgm.tokens_hint"),
    }
    raw = await ask_value(
        hint_html=f"🎚 <b>{parameter}</b>\n{hints[parameter]}",
    )

    if raw is None:
        await show_params(cb=cb)
        return

    await _set_param(cb=cb, parameter=parameter, raw=raw)


def _role_preview(text: str) -> str:
    """Return a compact preview of one saved role prompt"""

    if not text:
        return f"<i>{_(key='tgm.role_empty')}</i>"

    return f"<blockquote>{escape_html(value=clip(text=text, limit=350))}</blockquote>"


async def show_role(cb) -> None:
    """Display the saved role prompt library"""
    prompts = list_user_prompts()
    active_name = config.get(key="active_user_prompt", default="")
    enabled = bool(config.get(key="user_prompt_enabled", default=True))
    toggle_label = _(key="tgm.role_turn_on")
    toggle_state = _(key="tgm.off")

    if enabled:
        toggle_label = _(key="tgm.role_turn_off")
        toggle_state = _(key="tgm.on")

    rows = [[(f"{toggle_label} ({toggle_state})", "role:toggle")]]

    for index, prompt in enumerate(prompts):
        marker = ""

        if prompt.name == active_name:
            marker = "● "

        rows.append(
            [
                (
                    marker + clip(text=prompt.name, limit=BUTTON_LABEL_LIMIT - 2),
                    f"role:view:{index}",
                )
            ]
        )

    rows.append([(_(key="tgm.role_create_btn"), "role:create")])
    rows.append(back_row(target="menu:settings"))
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=(
            f"🎭 <b>{_(key='tgm.role_title')}</b>\n"
            f"<i>{_(key='tgm.role_count', n=len(prompts))}</i>"
        ),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def show_role_prompt(cb, index: int) -> None:
    """Display actions for one saved role prompt"""
    prompts = list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb)
        return

    prompt = prompts[index]
    active_name = config.get(key="active_user_prompt", default="")
    rows = []

    if prompt.name != active_name:
        rows.append([(_(key="tgm.role_select_btn"), f"role:select:{index}")])

    rows.extend(
        [
            [(_(key="tgm.role_edit_btn"), f"role:edit:{index}")],
            [(_(key="tgm.role_delete_btn"), f"role:delete:{index}")],
            back_row(target="menu:role"),
        ]
    )
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=(
            f"🎭 <b>{escape_html(value=prompt.name)}</b>\n"
            f"{_role_preview(text=prompt.text)}"
        ),
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def toggle_role(cb) -> None:
    """Toggle custom role prompts"""
    enabled = bool(config.get(key="user_prompt_enabled", default=True))
    config.set_value(key="user_prompt_enabled", value=not enabled)
    await show_role(cb=cb)


async def select_role_prompt(cb, index: int) -> None:
    """Select a saved role prompt"""
    prompts = list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb)
        return

    select_user_prompt(name=prompts[index].name)
    await show_role(cb=cb)


async def edit_role_flow(cb, index: int) -> None:
    """Edit a saved role prompt"""
    prompts = list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb)
        return

    prompt = prompts[index]
    raw = await ask_value(
        hint_html=(
            f"🎭 <b>{escape_html(value=prompt.name)}</b>\n"
            f"{_(key='tgm.role_edit_hint')}"
        )
    )

    if raw is None or not raw.strip():
        await show_role_prompt(cb=cb, index=index)
        return

    atomic_write_text(path=prompt.path, text=f"{raw.strip()}\n")
    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.role_saved"),
    )
    await show_role_prompt(cb=cb, index=index)


async def create_role_flow(cb) -> None:
    """Create a named role prompt"""
    name = await ask_value(
        hint_html=(
            f"🎭 <b>{_(key='tgm.role_create_btn')}</b>\n"
            f"{_(key='tgm.role_name_hint')}"
        )
    )

    if name is None or not name.strip():
        await show_role(cb=cb)
        return

    try:
        prompt = create_user_prompt(name=name)
    except ValueError:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_(key="tgm.role_name_invalid"),
            show_alert=True,
        )
        await show_role(cb=cb)
        return

    prompts = list_user_prompts()
    index = next(
        index for index, saved_prompt in enumerate(prompts) if saved_prompt.name == prompt.name
    )
    await edit_role_flow(cb=cb, index=index)


async def delete_role_flow(cb, index: int) -> None:
    """Confirm and delete a saved role prompt"""
    prompts = list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb)
        return

    prompt = prompts[index]
    answer = await ask_value(
        hint_html=(
            f"🗑 <b>{_(key='tgm.role_delete_btn')}</b>\n"
            f"{_(key='tgm.role_delete_hint')}\n"
            f"<code>{escape_html(value=prompt.name)}</code>"
        )
    )

    if answer == prompt.name:
        delete_user_prompt(name=prompt.name)

    await show_role(cb=cb)


async def show_settings(cb) -> None:
    """Display the root settings menu"""
    rows = [
        [
            (_("tgm.btn_models"), "menu:models"),
            (_("tgm.btn_providers"), "menu:providers"),
        ],
        [(_("tgm.btn_params"), "menu:params"), (_("tgm.btn_role"), "menu:role")],
        [(_("tgm.close"), "menu:close")],
    ]
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=f"⚙️ <b>{_('tgm.settings_title')}</b>",
        reply_markup=build_inline_keyboard(rows=rows),
    )
