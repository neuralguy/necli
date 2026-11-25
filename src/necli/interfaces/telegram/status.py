from __future__ import annotations

import asyncio

from necli.application.frontend.dependencies import FrontendServices
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.interfaces.shared.formatting import format_tokens
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import IncomingMessage, TelegramBridge
from necli.interfaces.telegram.event_mirror import format_provider_status
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.projection import TelegramProjection
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _progress_bar(value: float, limit: float, width: int = 10) -> str:
    """Render a bounded progress bar"""

    if limit <= 0:
        return "—" * width

    ratio = max(0.0, min(1.0, value / limit))
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled)


def format_status(*, services: FrontendServices, bridge: TelegramBridge, projection: TelegramProjection, localization: Localization) -> str:
    """Render current agent and session status"""
    runtime = services.runtime
    session = runtime.session

    if session is None:
        return localization.t(key="tgm.stop_none")

    selection = runtime.agent_run.model
    provider_id = selection.provider_id
    provider = services.providers.get_provider(provider_id=provider_id)
    model = None

    if provider is not None:
        model = next((item for item in provider.models if item.model_id == selection.model_id), None)

    ctx_limit = 0

    if model is not None:
        ctx_limit = model.context_window

    context_tokens = session.context_tokens
    api_id = provider_id or "—"
    activity_marker = "🟢 " + localization.t(key="tgm.st_idle")

    if bridge.agent_busy:
        activity_marker = "⚙️ " + localization.t(key="tgm.st_working")

    lines = [
        activity_marker,
        f"{localization.t(key='tgm.st_mode')}: <code>{escape_html(value=runtime.mode)}</code>",
        f"{localization.t(key='tgm.st_model')}: <code>{escape_html(value=runtime.model_label)}</code>",
        f"{localization.t(key='tgm.st_provider')}: <code>{escape_html(value=api_id)}</code>",
        f"{localization.t(key='tgm.st_workdir')}: <code>{escape_html(value=clip(text=str(runtime.working_directory), limit=40))}</code>",
        "",
    ]

    working = projection.working

    if working is not None:
        output_tokens = working.output_tokens + working.estimated_output_tokens + working.token_estimate
        out_prefix = ""

        if working.estimated_output_tokens or working.token_estimate:
            out_prefix = "~"

        activity = working.current

        if working.waiting:
            activity = localization.t(key="tgm.st_waiting_bg")

        if working.retry_status:
            activity = working.retry_status

        lines += [
            f"⏱ <b>{localization.t(key='tgm.st_round')}</b> · {localization.format_duration(seconds=working.elapsed)}",
            f"{localization.t(key='tgm.st_requests')}: {working.ai_requests}",
            f"{localization.t(key='tgm.st_calls')}: {working.call_count}",
            f"♻{format_tokens(tokens=working.cache_read_tokens)} · {localization.t(key='tgm.st_tokens_in')}: {format_tokens(tokens=working.input_tokens - working.cache_read_tokens)} · {localization.t(key='tgm.st_tokens_out')}: {out_prefix}{format_tokens(tokens=output_tokens)}",
            f"{localization.t(key='tgm.st_activity')}: {escape_html(value=clip(text=activity, limit=60))}",
            "",
        ]

    requests = 0
    tool_calls = 0

    for message in session.messages:
        if message.role == "assistant":
            requests += 1
        elif message.role == "tool_call":
            tool_calls += len(message.tool_calls)

    lines += [
        f"{localization.t(key='tgm.st_messages')}: {session.message_count}",
        f"{localization.t(key='tgm.st_session_requests')}: {requests}",
        f"{localization.t(key='tgm.st_session_calls')}: {tool_calls}",
        f"{localization.t(key='tgm.st_cost')}: ≈${session.total_cost:.4f}",
    ]
    provider_status = format_provider_status(providers=services.providers, provider=provider, model=selection, localization=localization)

    if provider_status:
        lines.append(provider_status)

    lines.append(f"{localization.t(key='tgm.st_context')}: <code>{_progress_bar(value=context_tokens, limit=ctx_limit)}</code> {format_tokens(tokens=context_tokens)}/{format_tokens(tokens=ctx_limit)}")

    return "\n".join(lines)


def mode_view(*, runtime: FrontendRuntimeService, localization: Localization) -> tuple[str, list]:
    """Render available agent modes and their controls"""
    lines = [f"🧩 <b>{localization.t(key='tgm.mode_title')}</b>"]
    rows = []

    for mode_id, emoji, desc_key in (
        ("agent", "🚀", "tgm.mode_desc_agent"),
        ("planning", "🧠", "tgm.mode_desc_planning"),
        ("swarm", "🔮", "tgm.mode_desc_swarm"),
    ):
        mark = ""

        if mode_id == runtime.mode:
            mark = "● "

        lines.append(f"{emoji} <b>{mode_id}</b> — {escape_html(value=localization.t(key=desc_key))}")
        rows.append([(f"{emoji} {mark}{mode_id}", f"modeset:{mode_id}")])

    return "\n".join(lines), rows


async def show_mode(cb, *, runtime: FrontendRuntimeService, bridge: TelegramBridge, localization: Localization) -> None:
    """Display available agent modes"""
    text, rows = mode_view(runtime=runtime, localization=localization)
    await bridge.edit_inline_message(callback_query=cb, text=text, reply_markup=build_inline_keyboard(rows=rows))


async def apply_mode(cb, new_mode: str, *, runtime: FrontendRuntimeService, bridge: TelegramBridge, localization: Localization) -> None:
    """Apply a selected agent mode"""

    if new_mode not in ("agent", "planning", "swarm"):
        await bridge.answer_callback(callback_query=cb, text="Unknown mode", show_alert=True)
        return

    runtime.set_mode(mode=new_mode)
    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.mode_switched", mode=new_mode))
    await show_mode(cb=cb, runtime=runtime, bridge=bridge, localization=localization)


def _interrupt_run(*, runtime: FrontendRuntimeService, bridge: TelegramBridge) -> None:
    """Set interruption flags and cancel active Telegram-owned execution"""
    runtime.hard_stop()

    if bridge.cancel_active_turn is not None:
        bridge.cancel_active_turn()


async def hard_stop(cb, *, runtime: FrontendRuntimeService, bridge: TelegramBridge, localization: Localization) -> None:
    """Escalate an active interruption to a hard stop"""
    _interrupt_run(runtime=runtime, bridge=bridge)
    await bridge.edit_inline_message(callback_query=cb, text=f"■ <b>{localization.t(key='tgm.stop_hard')}</b>", reply_markup=None)


def soft_stop(*, runtime: FrontendRuntimeService) -> bool:
    """Request graceful interruption before escalating to a hard stop"""
    return runtime.soft_stop()


def queue_telegram_action(action: str, placeholder_id: int | None = None, *, bridge: TelegramBridge) -> None:
    """Queue a Telegram service action with an optional placeholder message"""

    if not bridge.is_running or bridge.incoming_queue is None or bridge.chat_id is None:
        raise RuntimeError("Telegram action queue is unavailable")

    text = f"__tg_action__:{action}"

    if placeholder_id is not None:
        text = f"{text}:{placeholder_id}"

    bridge.incoming_queue.put_nowait(IncomingMessage(text=text, chat_id=bridge.chat_id, user_id=0, username=""))


def start_new_chat(*, runtime: FrontendRuntimeService, bridge: TelegramBridge) -> None:
    """Interrupt the active run and request a new chat through the turn queue"""
    _interrupt_run(runtime=runtime, bridge=bridge)
    queue_telegram_action(action="new_chat", bridge=bridge)
