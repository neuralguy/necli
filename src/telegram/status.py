"""Implement Telegram status displays, mode selection, and service actions

Functions:
    _progress_bar: Renders a bounded context usage bar
    format_status: Renders current agent and session status
    mode_view: Renders available modes and their controls
    show_mode: Displays available modes
    apply_mode: Applies a selected agent mode
    hard_stop: Escalates an active interruption
    soft_stop: Requests graceful interruption
    queue_telegram_action: Queues a Telegram service action
    start_new_chat: Interrupts the active run and queues a new chat
"""

from __future__ import annotations

import config
from apis.config import get_provider_balance, get_router_balance
from apis.model_catalog import get_context_limit
from commands.helpers import interrupt_controller
from config.i18n import format_duration
from config.i18n import t as _
from telegram.bridge import IncomingMessage, get_bridge
from telegram.keyboards import back_row, build_inline_keyboard
from telegram.view_helpers import clip, escape_html
from ui.formatting import format_tokens


def _progress_bar(value: float, limit: float, width: int = 10) -> str:
    """Render a bounded progress bar"""

    if limit <= 0:
        return "—" * width

    ratio = max(0.0, min(1.0, value / limit))
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled)


def format_status(state) -> str:
    """Render current agent and session status"""
    session = state.session
    busy = get_bridge().agent_busy
    ctx_limit = get_context_limit(model=state.cur_model)
    context_tokens = session.context_tokens
    api_id = config.get_active_api() or "—"

    activity_marker = "🟢 " + _(key="tgm.st_idle")

    if busy:
        activity_marker = "⚙️ " + _(key="tgm.st_working")

    lines = [
        f"📊 <b>{_('tgm.status_title')}</b>",
        activity_marker,
        (
            f"  {_(key='tgm.st_mode')}: "
            f"<code>{escape_html(value=state.mode_state.get('mode', 'agent'))}</code>"
        ),
        f"  {_(key='tgm.st_model')}: <code>{escape_html(value=state.cur_model)}</code>",
        f"  {_(key='tgm.st_provider')}: <code>{escape_html(value=api_id)}</code>",
        (
            f"  {_(key='tgm.st_workdir')}: "
            f"<code>{escape_html(value=clip(text=state.workdir, limit=40))}</code>"
        ),
        "",
    ]

    agent_run = state.agent_run
    working = None

    if agent_run is not None:
        working = agent_run.context.working_round

    if working is not None:
        output_tokens = (
            working.output_tokens + working.estimated_output_tokens + working.token_estimate
        )
        out_prefix = ""

        if working.estimated_output_tokens or working.token_estimate:
            out_prefix = "~"

        activity = working.current

        if working.waiting:
            activity = _(key="tgm.st_waiting_bg")

        if working.retry_status:
            activity = working.retry_status
        lines += [
            (f"⏱ <b>{_(key='tgm.st_round')}</b> · {format_duration(seconds=working.elapsed)}"),
            (
                f"  {_('tgm.st_requests')}: {working.ai_requests} · "
                f"{_('tgm.st_calls')}: {working.call_count}"
            ),
            (
                f"  {_(key='tgm.st_cache')}: "
                f"{format_tokens(n=working.cache_read_tokens)} · "
                f"{_(key='tgm.st_tokens_in')}: "
                f"{format_tokens(n=working.input_tokens)} · "
                f"{_(key='tgm.st_tokens_out')}: "
                f"{out_prefix}{format_tokens(n=output_tokens)}"
            ),
            (f"  {_(key='tgm.st_activity')}: {escape_html(value=clip(text=activity, limit=60))}"),
            "",
        ]

    lines += [
        (
            f"{_('tgm.st_messages')}: {session.message_count} · "
            f"{_('tgm.st_cost')}: ≈${session.total_cost:.4f}"
        ),
        (
            f"{_('tgm.st_context')}: <code>{_progress_bar(context_tokens, ctx_limit)}</code> "
            f"{format_tokens(n=context_tokens)}/{format_tokens(n=ctx_limit)}"
        ),
    ]

    balance = 0.0

    if api_id == "routers":
        balance = get_router_balance(router_id=config.get_active_api_model())
    elif api_id != "—":
        balance = get_provider_balance(provider_id=api_id)

    if balance:
        lines.append(f"\n{_(key='tgm.st_balance')}: {balance:g}$")

    return "\n".join(lines)


def mode_view(state) -> tuple[str, list]:
    """Render available agent modes and their controls"""
    current = state.mode_state.get("mode", "agent")
    lines = [f"🧩 <b>{_('tgm.mode_title')}</b>"]
    rows = []

    for mode_id, emoji, desc_key in (
        ("agent", "🚀", "tgm.mode_desc_agent"),
        ("planning", "🧠", "tgm.mode_desc_planning"),
        ("swarm", "🔮", "tgm.mode_desc_swarm"),
    ):
        mark = ""

        if mode_id == current:
            mark = "● "
        lines.append(f"{emoji} <b>{mode_id}</b> — {escape_html(value=_(key=desc_key))}")
        rows.append([(f"{mark}{emoji} {mode_id}", f"modeset:{mode_id}")])

    rows.append(back_row(target="menu:settings"))
    return "\n".join(lines), rows


async def show_mode(cb, state) -> None:
    """Display available agent modes"""
    text, rows = mode_view(state=state)
    await get_bridge().edit_inline_message(
        callback_query=cb,
        text=text,
        reply_markup=build_inline_keyboard(rows=rows),
    )


async def apply_mode(cb, state, new_mode: str) -> None:
    """Apply a selected agent mode"""

    if new_mode not in ("agent", "planning", "swarm"):
        await get_bridge().answer_callback(
            callback_query=cb,
            text="Unknown mode",
            show_alert=True,
        )
        return

    state.mode_state["mode"] = new_mode
    state.mode_state["changed"] = True
    agent_run = state.agent_run

    if agent_run is not None:
        agent_run.context.mode = new_mode

    if state.prompt_input is not None:
        state.prompt_input.mode = new_mode

    await get_bridge().answer_callback(
        callback_query=cb,
        text=_(key="tgm.mode_switched", mode=new_mode),
    )
    await show_mode(cb=cb, state=state)


async def hard_stop(cb) -> None:
    """Escalate an active interruption to a hard stop"""
    bridge = get_bridge()
    controller = interrupt_controller()

    if not controller.active:
        await bridge.answer_callback(callback_query=cb, text=_(key="tgm.stop_none"))
        return

    level = controller.escalate()

    if level >= 2:
        await bridge.edit_inline_message(
            callback_query=cb,
            text=f"■ <b>{_(key='tgm.stop_hard')}</b>",
            reply_markup=None,
        )
    else:
        await bridge.answer_callback(callback_query=cb, text=_(key="tgm.stop_soft"))


def soft_stop() -> bool:
    """Request graceful interruption before escalating to a hard stop"""
    controller = interrupt_controller()
    return bool(controller.active) and controller.escalate() == 1


def queue_telegram_action(action: str) -> None:
    """Queue a Telegram service action for the turn processor"""
    bridge = get_bridge()

    if not bridge.is_running or bridge.incoming_queue is None or bridge.chat_id is None:
        raise RuntimeError("Telegram action queue is unavailable")

    bridge.incoming_queue.put_nowait(
        IncomingMessage(
            text=f"__tg_action__:{action}",
            chat_id=bridge.chat_id,
            user_id=0,
            username="",
        )
    )


def start_new_chat(state) -> None:
    """Interrupt the active run and request a new chat through the turn queue"""
    agent_run = state.agent_run

    if agent_run is not None:
        agent_run.context.interrupted = True
        agent_run.context.hard_interrupted = True

    queue_telegram_action(action="new_chat")
