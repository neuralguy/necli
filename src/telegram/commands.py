"""Handle and register Telegram slash commands

Functions:
    cmd_stop: Handle the Telegram stop command
    cmd_start: Handle the Telegram start command
    cmd_status: Handle the Telegram status command
    cmd_plan: Handle the Telegram plan command
    cmd_settings: Handle the Telegram settings command
    cmd_new: Handle the Telegram new-chat command
    cmd_mode: Handle the Telegram mode command
    cmd_silent: Toggle buffered turn delivery from Telegram
    cmd_compress: Handle the Telegram compression command
    register_tg_menu: Register Telegram commands, listeners, and callbacks
"""

from __future__ import annotations

import config
from config.i18n import t as _
from config.logger import logger
from telegram.bridge import get_bridge
from telegram.callbacks import route_callback
from telegram.event_mirror import format_plan
from telegram.input import text_listener
from telegram.keyboards import build_inline_keyboard, build_reply_keyboard, reply_aliases
from telegram.menu_state import MENU
from telegram.status import (
    format_status,
    mode_view,
    queue_telegram_action,
    soft_stop,
    start_new_chat,
)
from telegram.view_helpers import escape_html
from telegram.views import setup as setup_views


async def cmd_stop(arg, message) -> None:
    """Handle the Telegram stop command"""
    bridge = get_bridge()

    if soft_stop():
        await bridge.send_immediate(
            text=_(key="tgm.stop_soft"),
            reply_markup=build_inline_keyboard(rows=[[(_(key="tgm.stop_interrupt"), "stop:hard")]]),
        )
    else:
        bridge.send(text=f"<i>{_(key='tgm.stop_none')}</i>")


async def cmd_start(arg, message) -> None:
    """Handle the Telegram start command"""
    state = MENU.cli_state
    model = ""

    if state is not None:
        model = state.cur_model

    get_bridge().send(
        text=(
            f"<b>{_(key='tgm.start_title')}</b>\n"
            f"model: <code>{escape_html(value=model)}</code>\n\n"
            f"{_(key='tgm.start_hint')}"
        ),
        reply_markup=build_reply_keyboard(),
    )


async def cmd_status(arg, message) -> None:
    """Handle the Telegram status command"""
    get_bridge().send(text=format_status(state=MENU.cli_state))


async def cmd_plan(arg, message) -> None:
    """Handle the Telegram plan command"""
    state = MENU.cli_state
    agent_run = getattr(state, "agent_run", None)
    context = None

    if agent_run is not None:
        context = agent_run.context

    plan = None

    if context is not None:
        plan = context.plan

    if not plan or not plan.steps:
        get_bridge().send(text=f"<i>{_(key='tgm.empty')}</i>")
        return

    get_bridge().send(text=format_plan(plan=plan))


async def cmd_settings(arg, message) -> None:
    """Handle the Telegram settings command"""
    await get_bridge().send_immediate(
        text=f"⚙️ <b>{_(key='tgm.settings_title')}</b>",
        reply_markup=build_inline_keyboard(
            rows=[
                [
                    (_(key="tgm.btn_models"), "menu:models"),
                    (_(key="tgm.btn_providers"), "menu:providers"),
                ],
                [
                    (_(key="tgm.btn_params"), "menu:params"),
                    (_(key="tgm.btn_role"), "menu:role"),
                ],
                [(_(key="tgm.close"), "menu:close")],
            ]
        ),
    )


async def cmd_new(arg, message) -> None:
    """Handle the Telegram new chat command"""
    start_new_chat(state=MENU.cli_state)


async def cmd_mode(arg, message) -> None:
    """Handle the Telegram mode command"""
    text, rows = mode_view(state=MENU.cli_state)
    await get_bridge().send_immediate(text=text, reply_markup=build_inline_keyboard(rows=rows))


async def cmd_silent(arg, message) -> None:
    """Toggle buffered turn delivery from Telegram"""
    bridge = get_bridge()
    enabled = not config.get_telegram_silent_mode()
    await bridge.set_silent_mode(enabled=enabled)

    if enabled:
        status = _(key="tgm.silent_enabled")
    else:
        status = _(key="tgm.silent_disabled")

    await bridge.send_immediate(text=f"<b>{status}</b>")


async def cmd_compress(arg, message) -> None:
    """Handle the Telegram compression command"""
    get_bridge().send(text=f"<i>{_(key='tgm.compress_requested')}</i>")
    queue_telegram_action(action="compress")


def register_tg_menu(state) -> None:
    """Register Telegram commands, text listeners, and callback routing"""
    bridge = get_bridge()

    if not bridge.is_running:
        return

    MENU.cli_state = state
    bridge.register_command(cmd="/start", handler=cmd_start)
    bridge.register_command(cmd="/new", handler=cmd_new)
    bridge.register_command(cmd="/status", handler=cmd_status)
    bridge.register_command(cmd="/plan", handler=cmd_plan)
    bridge.register_command(cmd="/stop", handler=cmd_stop)
    bridge.register_command(cmd="/compress", handler=cmd_compress)
    bridge.register_command(cmd="/settings", handler=cmd_settings)
    bridge.register_command(cmd="/menu", handler=cmd_settings)
    bridge.register_command(cmd="/mode", handler=cmd_mode)
    bridge.register_command(cmd="/silent", handler=cmd_silent)
    bridge.register_button_aliases(aliases=reply_aliases())
    bridge.register_text_listener(handler=text_listener)

    async def on_callback(data: str, cb):
        """Acknowledge and dispatch one inline callback"""
        await bridge.answer_callback(callback_query=cb)

        try:
            await route_callback(data=data, cb=cb)
        except Exception as error:
            logger.opt(exception=True).warning(f"Telegram callback failed for {data}: {error}")
            await bridge.answer_callback(
                callback_query=cb,
                text=f"{_(key='common.error')}: {error}",
                show_alert=True,
            )
            return

    bridge.register_callback_handler(handler=on_callback)
    bridge.set_bot_commands_sync(
        commands=[
            ("new", _(key="tgm.btn_new")),
            ("settings", _(key="tgm.btn_settings")),
            ("status", _(key="tgm.btn_status")),
            ("mode", _(key="tgm.btn_mode")),
            ("silent", _(key="tgm.btn_silent")),
            ("compress", _(key="tgm.btn_compress")),
            ("stop", _(key="tgm.btn_stop")),
        ]
    )
    setup_views()
