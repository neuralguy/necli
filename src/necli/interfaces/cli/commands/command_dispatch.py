import asyncio
import html

from rich.text import Text

from necli.interfaces.cli.commands.activity_display import _diagnose, _refresh_status
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.event_queue import (
    BACKGROUND_COMMAND,
    TELEGRAM_ACTION_PREFIX,
    _queue_background_resume,
)
from necli.interfaces.cli.commands.helpers import _print_response_separator
from necli.interfaces.cli.commands.maintenance_tasks import _schedule_recap_output
from necli.interfaces.cli.commands.slash import _handle_slash
from necli.interfaces.cli.commands.slash_handler import (
    _handle_compress,
    _handle_new_chat,
    _handle_switch_session,
    handle_slash_result,
)
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.commands.turn_execution import _resume_agent_for_background
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t


async def _run_immediate_slash(*, state: InteractiveState, text: str, slash_lock: asyncio.Lock, console) -> None:
    """Run one immediate slash command while holding the overlay lock"""
    async with slash_lock:
        await _run_slash(state=state, text=text, console=console)


async def _run_slash(*, state: InteractiveState, text: str, console) -> None:
    """Execute one queued slash or internal queue command"""
    if text == BACKGROUND_COMMAND:
        if state.background_resume_blocked or state.agent_run.context.hard_interrupted:
            _refresh_status(state=state)
            return

        if await _resume_agent_for_background(state=state):
            _print_response_separator(shell=state.shell)
            _schedule_recap_output(state=state)

        _refresh_status(state=state)
        return

    if text.startswith(TELEGRAM_ACTION_PREFIX):
        await _apply_tg_action(state=state, action=text[len(TELEGRAM_ACTION_PREFIX):])
        _refresh_status(state=state)
        _queue_background_resume(state=state)
        return

    try:
        with console.capture() as capture:
            if state.shell is None:
                raise RuntimeError("Slash command shell is not bound to the current run")
            action = await _handle_slash(cmd=text, model=state.cur_model, session=state.session, skills=state.agent_run.context.skills, services=state.frontend_services, shell=state.shell, insights_tasks=state.insights_tasks, insights_generate=state.insights_generate, settings_action=state.settings_action, telegram_bridge=state.telegram_bridge, projection=state.projection)
            await handle_slash_result(act=action, state=state)

        output = capture.get() or ""
        if output and state.shell is not None:
            state.shell.print_block_raw(text=output)

        try:
            store = state.projection.render_store

            if getattr(action, "do_new", False):
                store.clear()
            elif getattr(action, "do_compress", False):
                compression = state.session.latest_compression
                if compression is None:
                    summary = ""
                else:
                    summary = compression.summary
                store.add("compressed", {"timestamp": float(getattr(state, "compressed_at", 0.0) or 0.0), "summary": summary})
        except Exception as exc:
            _diagnose(state=state, level="debug", event_name="terminal.slash_render_failed", message="Rendering slash output failed", error=exc)

        if action.plugin_prompt is not None:
            state.agent_queue.submit_user(text=action.plugin_prompt)

    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.slash_failed", message="Slash command failed", error=exc, command=text.split(maxsplit=1)[0])
        if state.shell is not None:
            state.shell.show_notice(renderable=Text(text=f"Command {text.split(maxsplit=1)[0]} failed: {exc}", style=t(role="error", settings=state.frontend_services.settings)))
    finally:
        _refresh_status(state=state)
        _queue_background_resume(state=state)


async def _apply_tg_action(*, state: InteractiveState, action: str) -> None:
    """Apply one serialized Telegram menu action through the turn queue"""
    bridge = state.telegram_bridge
    name, _, placeholder = action.partition(":")

    try:
        if name == "stop_background":
            await state.frontend_runtime.stop_background_wait()
            state.background_resume_blocked = True

            if bridge is not None and bridge.is_running:
                await bridge.end_turn()
        elif name == "new_chat":
            await _handle_new_chat(state=state)

            if bridge is not None and bridge.is_running:
                bridge.send(f"<b>{tr(key='tgm.new_chat_done')}</b>")
        elif name == "switch_session":
            if placeholder != state.session.id:
                await _handle_switch_session(act=SlashResult(switch_session=placeholder), state=state, history="tail")

            if bridge is not None and bridge.is_running:
                bridge.send_session_history(session=state.session)
        elif name == "compress":
            summary = await _handle_compress(state=state)

            if bridge is None or not bridge.is_running:
                return

            if summary:
                text = html.escape(s=summary, quote=False)
            else:
                text = f"<i>{bridge.localization.t(key='tgm.compress_failed')}</i>"

            if placeholder:
                await bridge.replace_message_text(message_id=int(placeholder), text=text)
            else:
                bridge.send(text=text)
        else:
            _diagnose(state=state, level="warning", event_name="terminal.telegram_unknown_action", message="Unknown Telegram action", action=name)
    except Exception as exc:
        _diagnose(state=state, level="warning", event_name="terminal.telegram_action_failed", message="Telegram action failed", error=exc, action=name)

        if bridge is not None and bridge.is_running:
            if name == "switch_session":
                bridge.send(text=bridge.localization.t(key="tgm.session_switch_failed"), bypass_silent=True)
            else:
                bridge.send(f"❌ <i>tg action {name}: {exc}</i>")
