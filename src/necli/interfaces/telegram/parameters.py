from __future__ import annotations

from aiogram.exceptions import TelegramAPIError

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.shared.localization import LANG_DISPLAY, SUPPORTED_LANGS, Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT, MESSAGE_LIMIT
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import (
    back_row,
    build_inline_keyboard,
    build_settings_keyboard,
)
from necli.interfaces.telegram.menu_helpers import show_inline_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import clip, escape_html

_EFFORT_VALUES = ("", "low", "medium", "high", "xhigh", "max")


def _fmt_temp(v, *, localization: Localization) -> str:
    """Format a temperature value for display"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return localization.t(key="params.default_provider")

    return f"{float(v):.2f}"


def _fmt_effort(v: str, *, localization: Localization) -> str:
    """Format a reasoning-effort value for display"""
    return {
        "low": localization.t(key="params.effort_low"),
        "medium": localization.t(key="params.effort_medium"),
        "high": localization.t(key="params.effort_high"),
        "xhigh": localization.t(key="params.effort_xhigh"),
        "max": localization.t(key="params.effort_max"),
    }.get(v, localization.t(key="params.effort_default"))


async def show_params(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display generation parameter controls"""
    temp = services.settings.get(key="temperature")
    max_tok = int(services.settings.get(key="max_tokens", default=0) or 0)
    effort = str(services.settings.get(key="reasoning_effort", default="") or "")
    token_value = max_tok or localization.t(key="params.default_provider")
    rows = [
        [(clip(text=f"{localization.t(key='tgm.par_effort')}: {_fmt_effort(v=effort, localization=localization)}", limit=BUTTON_LABEL_LIMIT), "par:effort")],
        [(clip(text=f"{localization.t(key='tgm.par_temp')}: {_fmt_temp(v=temp, localization=localization)}", limit=BUTTON_LABEL_LIMIT), "par:temp")],
        [(clip(text=f"{localization.t(key='tgm.par_tokens')}: {token_value}", limit=BUTTON_LABEL_LIMIT), "par:tokens")],
    ]
    modes = []

    for mode in ("pro", "fast"):
        status = "off"

        if services.settings.get(key=mode, default=False):
            status = "on"

        modes.append((f"⚡ {localization.t(key=f'params.{mode}')}: {localization.t(key=f'params.{mode}_{status}')}", f"par:{mode}"))

    rows.extend([modes, back_row(target="menu:settings", localization=localization)])
    text = (
        f"🎚 <b>{localization.t(key='tgm.params_title')}</b>\n\n"
        f"{escape_html(value=localization.t(key='tgm.params_guide'))}"
    )
    await show_inline_menu(bridge=bridge, cb=cb, text=text, reply_markup=build_inline_keyboard(rows=rows))


async def show_effort(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display reasoning-effort choices"""
    current = str(services.settings.get(key="reasoning_effort", default="") or "")
    rows = []

    for value in _EFFORT_VALUES:
        marker = "🧠 "

        if value == current:
            marker = "✅ "
        rows.append([(marker + clip(text=_fmt_effort(v=value, localization=localization), limit=BUTTON_LABEL_LIMIT - 2), f"pareff:{value or '-'}")])

    rows.append(back_row(target="menu:params", localization=localization))
    await bridge.edit_inline_message(
        callback_query=cb,
        text=f"<b>{localization.t(key='tgm.par_effort')}</b>\n<i>{localization.t(key='tgm.current', value=_fmt_effort(v=current, localization=localization))}</i>",
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def set_effort(
    cb, value: str, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Store and display a reasoning effort value"""
    if value not in _EFFORT_VALUES:
        await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.unknown_effort"), show_alert=True)
        return

    services.settings.set_value(key="reasoning_effort", value=value)
    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.saved", setting="effort", value=_fmt_effort(v=value, localization=localization)))
    await show_params(cb=cb, services=services, bridge=bridge, state=state, localization=localization)


async def _set_param(
    parameter: str, raw: str, *, services: FrontendServices, bridge: TelegramBridge,
    state: TelegramMenuState, localization: Localization,
) -> bool:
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
            error = localization.t(key="params.invalid_number")
            value = None
        else:
            if not 0 <= value <= 2:
                error = localization.t(key="params.out_of_range_temp")
    elif parameter == "max_tokens":
        try:
            value = int(normalized)
        except ValueError:
            error = localization.t(key="params.invalid_int")
            value = 0
        else:
            if not 0 <= value <= 200000:
                error = localization.t(key="params.out_of_range_max")
    else:
        raise ValueError(f"Unknown generation parameter: {parameter}")

    if error is not None:
        await bridge.send_immediate(text=escape_html(value=error))
        return False

    services.settings.set_value(key=parameter, value=value)
    await show_params(cb=None, services=services, bridge=bridge, state=state, localization=localization)
    return True


async def flow_param_input(
    cb, parameter: str, *, services: FrontendServices, bridge: TelegramBridge,
    state: TelegramMenuState, localization: Localization,
) -> None:
    """Read and apply one numeric generation parameter"""
    hints = {"temperature": localization.t(key="tgm.temp_hint"), "max_tokens": localization.t(key="tgm.tokens_hint")}

    while True:
        raw = await ask_value(hint_html=f"🎚 <b>{parameter}</b>\n{hints[parameter]}", bridge=bridge, state=state, localization=localization)

        if raw is None:
            await show_params(cb=cb, services=services, bridge=bridge, state=state, localization=localization)
            return

        if await _set_param(parameter=parameter, raw=raw, services=services, bridge=bridge, state=state, localization=localization):
            return


def _role_preview(text: str, *, localization: Localization) -> str:
    """Return a compact preview of one saved role prompt"""
    if not text:
        return f"<i>{localization.t(key='tgm.role_empty')}</i>"

    return f"<blockquote>{escape_html(value=clip(text=text, limit=350))}</blockquote>"


async def show_role(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Display the saved role prompt library"""
    prompts = user_prompts.list_user_prompts()
    active = user_prompts.get_active_user_prompt()
    active_name = ""

    if active is not None:
        active_name = active.name
    enabled = bool(services.settings.get(key="user_prompt_enabled", default=True))
    toggle_label = localization.t(key="tgm.role_turn_on")
    toggle_state = localization.t(key="tgm.off")

    if enabled:
        toggle_label = localization.t(key="tgm.role_turn_off")
        toggle_state = localization.t(key="tgm.on")
    rows = [[(f"{toggle_label} ({toggle_state})", "role:toggle")]]

    for index, prompt in enumerate(prompts):
        marker = "🎭 "

        if prompt.name == active_name:
            marker = "✅ "
        rows.append([(marker + clip(text=prompt.name, limit=BUTTON_LABEL_LIMIT - 2), f"role:view:{index}")])

    rows.append([(localization.t(key="tgm.role_create_btn"), "role:create")])
    rows.append(back_row(target="menu:settings", localization=localization))
    text = (
        f"🎭 <b>{localization.t(key='tgm.role_title')}</b>\n"
        f"<i>{localization.t(key='tgm.role_count', n=len(prompts))}</i>\n\n"
        f"{escape_html(value=localization.t(key='tgm.role_guide'))}"
    )
    await show_inline_menu(bridge=bridge, cb=cb, text=text, reply_markup=build_inline_keyboard(rows=rows))


async def show_role_prompt(
    cb, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Display actions for one saved role prompt"""
    prompts = user_prompts.list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    prompt = prompts[index]
    active = user_prompts.get_active_user_prompt()
    rows = []

    if active is None or prompt.name != active.name:
        rows.append([(localization.t(key="tgm.role_select_btn"), f"role:select:{index}")])

    rows.extend([[(localization.t(key="tgm.role_edit_btn"), f"role:edit:{index}")], [(localization.t(key="tgm.role_delete_btn"), f"role:delete:{index}")], back_row(target="menu:role", localization=localization)])
    await show_inline_menu(bridge=bridge, cb=cb, text=f"🎭 <b>{escape_html(value=prompt.name)}</b>\n{_role_preview(text=prompt.text, localization=localization)}", reply_markup=build_inline_keyboard(rows=rows))


async def toggle_role(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Toggle custom role prompts"""
    enabled = bool(services.settings.get(key="user_prompt_enabled", default=True))
    services.settings.set_value(key="user_prompt_enabled", value=not enabled)
    await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)


async def select_role_prompt(
    cb, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Select a saved role prompt"""
    prompts = user_prompts.list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    user_prompts.select_user_prompt(name=prompts[index].name)
    await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)


async def _send_role_text(*, name: str, text: str, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Send the saved prompt in one code block or as a complete text document"""
    if len(text.encode(encoding="utf-16-le")) // 2 <= MESSAGE_LIMIT:
        await bridge.send_immediate(text=f"<pre>{escape_html(value=text)}</pre>", split=False)
        return

    try:
        await bridge.send_document(content=text.encode(encoding="utf-8"), filename=f"{name}.txt")
    except (RuntimeError, TelegramAPIError) as error:
        state.diagnostics.record(
            level="warning", event_name="telegram.prompt_file.send_failed",
            message="Не удалось отправить файл промпта в Telegram", values={"exception": error},
        )
        await bridge.send_immediate(text=escape_html(value=localization.t(key="tgm.prompt_file_send_failed")))


async def edit_role_flow(
    cb, index: int, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Edit a saved role prompt"""
    prompts = user_prompts.list_user_prompts()

    if not 0 <= index < len(prompts):
        await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    prompt = prompts[index]

    if prompt.text:
        await _send_role_text(name=prompt.name, text=prompt.text, bridge=bridge, state=state, localization=localization)

    raw = await ask_value(
        hint_html=f"🎭 <b>{escape_html(value=prompt.name)}</b>\n{localization.t(key='tgm.role_edit_hint')}",
        bridge=bridge, state=state, localization=localization, accept_text_file=True,
    )

    if raw is None or not raw.strip():
        await show_role_prompt(cb=cb, index=index, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    user_prompts.update_user_prompt(name=prompt.name, text=raw)
    await show_role_prompt(cb=None, index=index, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)


async def create_role_flow(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization, user_prompts: UserPromptRepository,
) -> None:
    """Create a named role prompt"""
    name = await ask_value(hint_html=f"<b>{localization.t(key='tgm.role_create_btn')}</b>\n{localization.t(key='tgm.role_name_hint')}", bridge=bridge, state=state, localization=localization)

    if name is None or not name.strip():
        await show_role(cb=cb, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    try:
        prompt = user_prompts.create_user_prompt(name=name.strip())
    except ValueError:
        await bridge.send_immediate(text=escape_html(value=localization.t(key="tgm.role_name_invalid")))
        await show_role(cb=None, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)
        return

    prompts = user_prompts.list_user_prompts()
    index = next(index for index, saved_prompt in enumerate(prompts) if saved_prompt.name == prompt.name)
    await edit_role_flow(cb=None, index=index, services=services, bridge=bridge, state=state, localization=localization, user_prompts=user_prompts)


async def show_language_settings(cb, *, bridge: TelegramBridge, localization: Localization) -> None:
    current = localization.get_lang()
    choices = [
        (f"✓ {LANG_DISPLAY[lang]}" if lang == current else LANG_DISPLAY[lang], f"language:{lang}")
        for lang in SUPPORTED_LANGS
    ]
    await bridge.edit_inline_message(
        callback_query=cb,
        text=f"<b>{localization.t(key='lang.title')}</b>\n\n{localization.t(key='lang.subtitle')}",
        reply_markup=build_inline_keyboard(rows=[choices, back_row(localization=localization)]),
    )


async def show_silent_settings(cb, *, bridge: TelegramBridge, localization: Localization) -> None:
    """Explain silent delivery and show the saved controls"""
    status = "tgm.silent_disabled"
    toggle = "tgm.silent_enable_btn"

    if bridge.services.settings.get(key="telegram_silent_mode", default=False):
        status = "tgm.silent_enabled"
        toggle = "tgm.silent_disable_btn"

    tools = localization.t(key="tgm.silent_tools_btn")
    answer = localization.t(key="tgm.silent_answer_btn")

    if bridge.silent_tool_dump:
        tools = f"✓ {tools}"
    else:
        answer = f"✓ {answer}"

    await bridge.edit_inline_message(
        callback_query=cb,
        text=f"<b>{localization.t(key=status)}</b>\n\n{localization.t(key='tgm.silent_description')}",
        reply_markup=build_inline_keyboard(rows=[
            [(localization.t(key=toggle), "silent:toggle")],
            [(tools, "silent:tools"), (answer, "silent:answer")],
            back_row(localization=localization),
        ]),
    )


def settings_text(*, localization: Localization) -> str:
    """Render the same settings guide on entry and on returning to the menu"""
    title = escape_html(value=localization.t(key="tgm.settings_title"))
    guide = escape_html(value=localization.t(key="tgm.settings_guide"))
    return f"⚙️ <b>{title}</b>\n\n{guide}"


async def show_settings(
    cb, *, services: FrontendServices, bridge: TelegramBridge, state: TelegramMenuState,
    localization: Localization,
) -> None:
    """Display the root settings menu"""
    state.settings_actions.clear()
    await bridge.edit_inline_message(
        callback_query=cb,
        text=settings_text(localization=localization),
        reply_markup=build_settings_keyboard(
            silent_enabled=bool(services.settings.get(key="telegram_silent_mode", default=False)),
            localization=localization,
        ),
    )
