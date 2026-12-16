from __future__ import annotations

from necli.application.frontend.dependencies import FrontendServices
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.interfaces.shared.formatting import format_tokens
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import IncomingMessage, TelegramBridge
from necli.interfaces.telegram.event_mirror import format_provider_status
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.projection import TelegramProjection, TelegramSubagentUsage
from necli.interfaces.telegram.view_helpers import escape_html


def _progress_bar(value: float, limit: float, width: int = 10) -> str:
    """Render a bounded progress bar"""

    if limit <= 0:
        return "—" * width

    ratio = max(0.0, min(1.0, value / limit))
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled)


def _token_line(*, cache_tokens: int, input_tokens: int, output_tokens: int) -> str:
    """Show cached and uncached input separately from output"""
    return f"♻{format_tokens(tokens=cache_tokens)} · ⬆️ {format_tokens(tokens=input_tokens - cache_tokens)} · ⬇️ {format_tokens(tokens=output_tokens)}"


def _subagent_line(*, usage: TelegramSubagentUsage, label: str) -> str:
    """Render subagent tokens and cost together"""
    tokens = _token_line(cache_tokens=usage.cache_read_tokens, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens)
    return f"{label}: {tokens} · {usage.cost:.2f}$"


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
    working = projection.working
    state_key = "tgm.st_idle"

    if working is not None and working.waiting:
        state_key = "tgm.st_waiting_bg"
    elif bridge.agent_busy:
        state_key = "tgm.st_working"

    lines = [f"⌛ {localization.t(key=state_key)}"]
    provider_status = format_provider_status(
        providers=services.providers, provider=provider, model=selection, localization=localization,
        routed_provider_id=projection.routed_provider(session=session, router_id=selection.model_id),
        show_reset_times=True, refresh_usage=True,
    )

    if provider_status:
        lines.append(provider_status)

    lines += [
        f"🧠 {localization.t(key='tgm.st_context')}: <code>{_progress_bar(value=context_tokens, limit=ctx_limit)}</code> {format_tokens(tokens=context_tokens)}/{format_tokens(tokens=ctx_limit)}",
        "",
        f"🚀 {localization.t(key='tgm.st_mode')}: <code>{escape_html(value=runtime.mode)}</code>",
        f"🤖 {localization.t(key='tgm.st_model')}: <code>{escape_html(value=runtime.model_label)}</code>",
        f"🔌 {localization.t(key='tgm.st_provider')}: <code>{escape_html(value=api_id)}</code>",
        f"📁 {localization.t(key='tgm.st_workdir')}: <code>{escape_html(value=str(runtime.working_directory))}</code>",
        "",
    ]

    requests = 0
    tool_calls = 0

    for message in session.messages:
        if message.role == "assistant":
            requests += 1
        elif message.role == "tool_call":
            tool_calls += len(message.tool_calls)

    agent_cost = session.agent_cost
    subagent_usage = TelegramSubagentUsage.from_session(session=session)
    cost_label = localization.t(key="tgm.st_cost")
    subagents_label = localization.t(key="tgm.st_subagents")
    requests_label = localization.t(key="tgm.st_requests")
    calls_label = localization.t(key="tgm.st_calls")
    lines += [
        f"📊 <b>{localization.t(key='tgm.st_session')}:</b>",
        f"✉️ {localization.t(key='tgm.st_messages')}: {session.message_count}",
        f"⚡ {requests_label}: {requests}",
        f"🛠️ {calls_label}: {tool_calls}",
        _token_line(cache_tokens=session.cache_read_tokens, input_tokens=session.input_tokens, output_tokens=session.output_tokens),
        f"💰 {cost_label}: {agent_cost:.2f}$",
        _subagent_line(usage=subagent_usage, label=subagents_label),
    ]

    if working is not None:
        round_end_cost = working.ended_cost
        round_end_subagent_usage = working.ended_subagent_usage

        if round_end_cost is None:
            round_end_cost = agent_cost

        if round_end_subagent_usage is None:
            round_end_subagent_usage = subagent_usage

        lines += [
            "",
            f"📋 <b>{localization.t(key='tgm.st_round')}</b> · {localization.format_duration(seconds=working.elapsed)}",
            f"⚡ {requests_label}: {working.ai_requests}",
            f"🛠️ {calls_label}: {working.call_count}",
            _token_line(cache_tokens=working.cache_read_tokens, input_tokens=working.input_tokens, output_tokens=working.output_tokens),
            f"💰 {cost_label}: {max(0.0, round_end_cost - working.started_cost):.2f}$",
            _subagent_line(usage=round_end_subagent_usage.since(start=working.started_subagent_usage), label=subagents_label),
        ]

    return "\n".join(lines)


async def show_status(
    *,
    services: FrontendServices,
    bridge: TelegramBridge,
    projection: TelegramProjection,
    localization: Localization,
    message_id: int | None = None,
) -> None:
    """Send the current status or refresh an existing status message"""
    text = format_status(services=services, bridge=bridge, projection=projection, localization=localization)
    reply_markup = build_inline_keyboard(rows=[[(localization.t(key="tgm.btn_refresh_status"), "status:refresh")]])

    if message_id is None:
        await bridge.send_immediate(text=text, reply_markup=reply_markup)
    else:
        await bridge.edit_message_text_by_id(message_id=message_id, text=text, reply_markup=reply_markup)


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
    stop_background = runtime.agent_run.context.waiting_for_background or runtime.agent_run.context.has_running_subagents()
    _interrupt_run(runtime=runtime, bridge=bridge)

    if stop_background:
        queue_telegram_action(action="stop_background", bridge=bridge)

    await bridge.answer_callback(callback_query=cb)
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
