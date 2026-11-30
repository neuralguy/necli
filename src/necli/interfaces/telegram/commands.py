from __future__ import annotations

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.user_prompts import UserPromptRepository
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.event_mirror import format_plan
from necli.interfaces.telegram.input import text_listener
from necli.interfaces.telegram.keyboards import (
    bot_commands,
    build_inline_keyboard,
    build_reply_keyboard,
    build_settings_keyboard,
    reply_aliases,
    sessions_button_labels,
)
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.parameters import settings_text
from necli.interfaces.telegram.poll import TelegramPollInteraction
from necli.interfaces.telegram.remote_control import TelegramRemoteControl
from necli.interfaces.telegram.sessions_menu import show_sessions
from necli.interfaces.telegram.status import (
    format_status,
    mode_view,
    soft_stop,
    start_new_chat,
)
from necli.interfaces.telegram.subagent_views import TelegramSubagentViews
from necli.interfaces.telegram.view_helpers import escape_html


async def cmd_stop(*, bridge: TelegramBridge, services: FrontendServices, localization: Localization) -> None:
    """Handle the Telegram stop command"""

    if not bridge.agent_busy:
        await bridge.send_immediate(text=f"<i>{localization.t(key='tgm.stop_none')}</i>")
        return

    runtime = services.runtime
    prompt = "tgm.stop_soft"

    if runtime.agent_run.context.waiting_for_background and not runtime.turn_active:
        prompt = "tgm.stop_background"
    else:
        soft_stop(runtime=runtime)

    await bridge.send_immediate(
        text=localization.t(key=prompt),
        reply_markup=build_inline_keyboard(rows=[[(localization.t(key="tgm.stop_interrupt"), f"stop:hard:{bridge.turn_generation}")]]),
    )


async def cmd_start(arg, message, *, bridge: TelegramBridge, services: FrontendServices, localization: Localization, desktop_control: bool = True) -> None:
    """Handle the Telegram start command"""
    runtime = services.runtime
    model = runtime.model_label

    await bridge.send_immediate(
        text=(
            f"<b>{localization.t(key='tgm.start_title')}</b>\n"
            f"model: <code>{escape_html(value=model)}</code>\n\n"
            f"{localization.t(key='tgm.start_hint')}"
        ),
        reply_markup=build_reply_keyboard(localization=localization, desktop_control=desktop_control),
    )


async def cmd_status(arg, message, *, bridge: TelegramBridge, services: FrontendServices, state: TelegramMenuState, localization: Localization) -> None:
    """Handle the Telegram status command"""
    await bridge.send_immediate(text=format_status(services=services, bridge=bridge, projection=state.projection, localization=localization))


async def cmd_plan(arg, message, *, bridge: TelegramBridge, services: FrontendServices, localization: Localization) -> None:
    """Handle the Telegram plan command"""
    runtime = services.runtime
    agent_run = runtime.agent_run if runtime is not None else None
    context = None

    if agent_run is not None:
        context = agent_run.context

    plan = None

    if context is not None:
        plan = context.plan

        if plan is None and context.plan_service is not None:
            plan = context.plan_service.load()

    if not plan or not plan.steps:
        await bridge.send_immediate(text=f"<i>{localization.t(key='tgm.empty')}</i>")
        return

    await bridge.send_immediate(text=format_plan(plan=plan))


async def cmd_settings(arg, message, *, bridge: TelegramBridge, localization: Localization) -> None:
    """Handle the Telegram settings command"""
    await bridge.send_immediate(
        text=settings_text(localization=localization),
        reply_markup=build_settings_keyboard(
            silent_enabled=bool(bridge.services.settings.get(key="telegram_silent_mode", default=False)),
            localization=localization,
        ),
    )


async def cmd_new(arg, message, *, bridge: TelegramBridge, services: FrontendServices, state: TelegramMenuState) -> None:
    """Handle the Telegram new chat command"""
    start_new_chat(runtime=services.runtime, bridge=bridge)
    state.session_generation = ""
    state.session_entries.clear()
    state.projection.reset_round()


async def cmd_mode(arg, message, *, bridge: TelegramBridge, services: FrontendServices, localization: Localization) -> None:
    """Handle the Telegram mode command"""
    text, rows = mode_view(runtime=services.runtime, localization=localization)
    await bridge.send_immediate(text=text, reply_markup=build_inline_keyboard(rows=rows))


async def cmd_silent(arg, message, *, bridge: TelegramBridge, localization: Localization) -> None:
    """Toggle buffered turn delivery from Telegram"""
    enabled = not bridge.services.settings.get(key="telegram_silent_mode", default=False)
    await bridge.set_silent_mode(enabled=enabled)

    if enabled:
        status = localization.t(key="tgm.silent_enabled")
    else:
        status = localization.t(key="tgm.silent_disabled")

    await bridge.send_immediate(text=f"<b>{status}</b>")


async def cmd_compress(*, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
    """Ask for confirmation before queuing history compression"""
    message_id = await bridge.send_immediate(
        text=localization.t(key="tgm.compress_confirm"),
        reply_markup=build_inline_keyboard(rows=[[
            (localization.t(key="tgm.btn_compress"), "compress:confirm"),
            (localization.t(key="tgm.cancel_btn"), "compress:cancel"),
        ]]),
    )

    if message_id is not None:
        state.compression_prompt_id = message_id


def register_tg_menu(
    *,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    services: FrontendServices,
    localization: Localization,
    subagent_views: TelegramSubagentViews,
    poll: TelegramPollInteraction,
    remote: TelegramRemoteControl | None,
    user_prompts: UserPromptRepository,
    diagnostics: DiagnosticSink,
) -> None:
    """Register Telegram commands, text listeners, and callback routing"""

    if not bridge.is_running:
        return

    desktop_control = remote is not None
    bridge.register_command(cmd="/start", handler=lambda arg, message: cmd_start(arg=arg, message=message, bridge=bridge, services=services, localization=localization, desktop_control=desktop_control))
    bridge.register_command(cmd="/new", handler=lambda arg, message: cmd_new(arg=arg, message=message, bridge=bridge, services=services, state=state))
    bridge.register_command(cmd="/status", handler=lambda arg, message: cmd_status(arg, message, bridge=bridge, services=services, state=state, localization=localization))
    bridge.register_command(cmd="/plan", handler=lambda arg, message: cmd_plan(arg, message, bridge=bridge, services=services, localization=localization))
    bridge.register_command(cmd="/stop", handler=lambda arg, message: cmd_stop(bridge=bridge, services=services, localization=localization))
    bridge.register_command(cmd="/compress", handler=lambda arg, message: cmd_compress(bridge=bridge, state=state, localization=localization))
    bridge.register_command(cmd="/settings", handler=lambda arg, message: cmd_settings(arg, message, bridge=bridge, localization=localization))
    bridge.register_command(cmd="/menu", handler=lambda arg, message: cmd_settings(arg, message, bridge=bridge, localization=localization))
    bridge.register_command(cmd="/mode", handler=lambda arg, message: cmd_mode(arg, message, bridge=bridge, services=services, localization=localization))
    bridge.register_command(cmd="/silent", handler=lambda arg, message: cmd_silent(arg, message, bridge=bridge, localization=localization))
    bridge.register_button_aliases(aliases=reply_aliases(desktop_control=desktop_control))
    sessions_labels = sessions_button_labels()

    async def on_text(text: str, *, message_id: int | None = None) -> bool:
        """Open the session catalog from its reply button or handle menu input"""
        sessions_button = text.lower() in sessions_labels
        handled = await text_listener(text=text, bridge=bridge, state=state, localization=localization, menu_button=sessions_button, message_id=message_id)

        if sessions_button:
            await show_sessions(bridge=bridge, state=state, services=services, localization=localization)
            return True

        return handled

    bridge.register_text_listener(handler=on_text)

    if remote is not None:
        remote.register()

    async def on_callback(data: str, cb):
        """Acknowledge and dispatch one inline callback"""
        handled_answer = (
            data.startswith(("sessions:", "compress:", "cfg:", "cfginput:", "mdlsel:m:", "poll:", "modeset:", "language:"))
            or data.startswith("stop:hard:")
            or (data.startswith("prda:") and data.endswith(":activate"))
        )

        if not handled_answer:
            state.spawn(coro=bridge.answer_callback(callback_query=cb))

        try:
            await route_callback(data=data, cb=cb, bridge=bridge, state=state, services=services, localization=localization, subagent_views=subagent_views, poll=poll, user_prompts=user_prompts, desktop_control=desktop_control)
        except Exception as error:
            diagnostics.record(level="WARNING", event_name="telegram_callback_failed", message=f"Telegram callback failed for {data}: {error}", values={"exception": error})
            await bridge.answer_callback(
                callback_query=cb,
                text=f"{localization.t(key='common.error')}: {error}",
                show_alert=True,
            )
            return

    bridge.register_callback_handler(handler=on_callback)
    bridge.set_bot_commands_sync(commands=bot_commands(localization=localization))
