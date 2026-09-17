"""Run the interactive shell and coordinate user turns, slash commands, Telegram events, and background tasks

Constants:
    _CMD_BG_RESUME - Identifies internal queue submissions that resume the agent after background work
    _CMD_TG_ACTION - Prefixes internal queue submissions that apply Telegram menu actions

Objects:
    console - Provides Rich output used by the interactive entry point

Functions:
    _log_task_error - Reports failures from detached asyncio tasks
    _start_data_cleanup - Starts periodic runtime-data cleanup in a background thread
    _set_activity_status - Updates activity state in the prompt and terminal title
    _notify_turn_done - Dispatches the optional desktop turn-completion notification
    _set_memory_cleanup_indicator - Updates the dynamic memory-cleanup indicator
    _make_status_refresher - Builds a thread-safe status refresh callback for agent hooks
    _refresh_status - Refreshes shell status, queued messages, and current agent context bindings
    _ctrl_o_replay - Replays the current round with the requested tool-preview expansion state
    _run_immediate_slash - Runs one immediate slash command while holding the overlay lock
    interactive - Resolves startup configuration and runs the interactive shell
    _mirror_user_to_tg - Mirrors a submitted user message to the Telegram presenter when connected
    _run_turn - Executes one queued user turn and presents its events
    _run_slash - Executes one slash command and applies its result
    _tg_pump - Converts incoming Telegram messages into shell submissions
    _bg_pump - Converts background-task completion signals into shell submissions
    _apply_tg_action - Applies one serialized Telegram menu action
    _handle_tg_compress - Runs history compression requested from Telegram
    _maybe_cleanup_memory - Schedules long-term memory cleanup when it is due
    _maybe_launch_recap - Schedules an API recap when the current session qualifies
    _schedule_recap_output - Detaches recap delivery from the sequential turn worker
    _stop_memory_tasks - Cancels memory cleanup tasks during shutdown
    _stop_recap_tasks - Cancels recap generation and delivery tasks during shutdown
    _stop_round_compress_task - Cancels an active round-compression request during shutdown
    _autoprune_profile - Resolves the active autoprune profile for the current API session
    _generate_round_compress - Generates one pending history-compression result
    _apply_pending_round_compress - Commits a pending history-compression result on a safe history boundary
    _maybe_auto_compress - Starts LLM history compression when a configured threshold is reached
    _clear_goal - Removes the active goal from state and the terminal
    _continue_goal_work - Continues the main agent with evaluator findings
    _evaluate_completed_goal - Evaluates final work and continues until acceptance or waiting
    _resume_agent_for_background - Runs a continuation turn for completed background tasks
"""

import asyncio
import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import click
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console
from rich.markup import escape
from rich.text import Text

import agent as gsagent
import apis.model_catalog as app_models
import config
import config.logger as runtime_logger_module
from agent.bootstrap import create_agent_run
from agent.context import AgentContext, get_current_context, set_current_context
from agent.loop import _partition_background_results
from agent.models import AgentMode, UserRequest
from apis.agent_adapter import (
    api_compress_history,
    api_new_chat,
    api_recap,
    create_api_session,
    get_api_session,
    restore_api_session_history,
)
from apis.chatgpt_usage import (
    refresh_connected_chatgpt_usage,
    subscribe_chatgpt_usage,
)
from apis.lsp_client import init_lsp_from_config, shutdown_lsp
from apis.mcp_client import init_mcp_from_config, list_mcp_servers, shutdown_mcp
from apis.registry import get_definition, reload_providers
from commands.agent_queue import AgentQueue
from commands.goal import GoalEvaluation, evaluate_goal
from commands.helpers import (
    _print_response_separator,
    _print_welcome,
    _resolve_or_exit,
    _run_with_interrupt,
    _save_termios,
    interrupt_controller,
)
from commands.interactive_state import InteractiveState
from commands.interactive_status import build_status_line
from commands.menus.insights import stop_background_insights_tasks
from commands.onboarding import _ensure_default_provider, needs_onboarding, run_onboarding
from commands.registry import is_immediate
from commands.slash import _handle_slash
from commands.slash_handler import (
    _handle_compress,
    _handle_new_chat,
    handle_slash_result,
    stop_background_commit_tasks,
)
from commands.update import check as update_check
from commands.update import startup_check as update_startup
from config.autoprune import feature_applies_to_llm, feature_profile, profile_get
from config.data_cleanup import maybe_cleanup
from config.i18n import t as tr
from config.logger import logger
from config.settings import get as settings_get
from config.settings import memory_enabled
from config.themes import t
from memory import maybe_cleanup_memories
from memory.cleanup import cleanup_due
from prompts.notices import build_mode_switch_notice
from prompts.session import COMPRESS_PROMPT
from session import storage
from session.session import Session
from telegram.bridge import IncomingMessage, get_bridge
from telegram.commands import cmd_start, register_tg_menu
from telegram.presenter import TelegramEventHandler
from tools.runtime.background import (
    clear_finish_event,
    drain_finished_results_anywhere,
    get_finish_event,
    has_pending_finished_anywhere,
    register_event_loop,
)
from tools.runtime.models import BackgroundTaskNotification
from tools.runtime.result_cache import use_result_cache
from ui import mascot_hooks
from ui.agent.presenter import RichAgentPresenter
from ui.agent.replay import (
    clear_terminal,
    print_session_history,
    replay,
    set_welcome_capture,
)
from ui.agent.tool_view import is_expanded_preview
from ui.clipboard import cleanup_old_images
from ui.file_context import expand_at_references
from ui.notifications import notify_turn_finished
from ui.overlays import paint
from ui.prompt import InputPrompt
from ui.shell import (
    Shell,
    ensure_static_blank,
    get_shell,
)
from ui.shell import print_static as _static
from ui.submissions import (
    SUBMIT_BG_RESUME,
    SUBMIT_EOF,
    SUBMIT_INTERRUPT,
    SUBMIT_SLASH,
    SUBMIT_TG,
    SUBMIT_USER,
)
from ui.terminal_title import set_session_terminal_title

console = Console()

_CMD_BG_RESUME = "\x00bg-resume"
_CMD_TG_ACTION = "\x00tg-action:"


def _log_task_error(task: asyncio.Task) -> None:
    """Report a failure from one detached asyncio task"""

    if task.cancelled():
        return

    exc = task.exception()

    if exc is not None:
        logger.warning(f"task {task.get_name()} failed: {exc}", exc_info=exc)


def _start_data_cleanup() -> None:
    """Start periodic runtime-data cleanup in a background thread"""

    def _worker() -> None:
        """Run one runtime-data cleanup attempt"""

        try:
            maybe_cleanup()
        except Exception as exc:
            logger.error(f"data cleanup worker failed: {exc}", exc_info=True)

    try:
        threading.Thread(target=_worker, name="data-cleanup", daemon=True).start()
    except RuntimeError as exc:
        logger.error(f"failed to start data cleanup thread: {exc}", exc_info=True)


def _set_activity_status(state: InteractiveState, status: str) -> None:
    """Update activity state in the prompt and terminal title"""

    prompt_input = getattr(state, "prompt_input", None)

    if prompt_input is not None and hasattr(prompt_input, "set_activity_status"):
        prompt_input.set_activity_status(status=status, session=state.session)
        return

    try:
        set_session_terminal_title(session=state.session, status=status)
    except Exception as exc:
        logger.error(f"terminal activity status update failed: {exc}", exc_info=True)


def _notify_turn_done(elapsed: float | None, *, cancelled: bool = False) -> None:
    """Dispatch the optional desktop turn-completion notification"""

    try:
        notify_turn_finished(elapsed=elapsed, cancelled=cancelled)
    except Exception as exc:
        logger.error(f"turn-finish notification failed: {exc}", exc_info=True)


def _set_memory_cleanup_indicator(active: bool) -> None:
    """Update the dynamic memory-cleanup indicator"""

    shell = get_shell()

    if shell is None:
        return

    key = "memory-cleanup"

    if not active:
        shell.clear_dynamic(key=key)
        return

    frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def _frame() -> Text:
        """Render the current memory-cleanup spinner frame"""

        frame = frames[int(time.monotonic() * 10) % len(frames)]
        return Text(
            f"  {frame} {tr(key='memory.cleanup_running')}",
            style=t(role="info"),
        )

    shell.set_dynamic(key=key, renderable=_frame)


def _make_status_refresher(state: InteractiveState) -> Callable[[], None]:
    """Build a thread-safe status refresh callback for agent hooks"""

    def _refresh() -> None:
        """Refresh status on the shell event loop"""

        shell = get_shell()

        if shell is not None:
            loop = getattr(shell, "_loop", None)
        else:
            loop = None

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if loop is not None and running is not loop:
            try:
                loop.call_soon_threadsafe(_refresh_status, state)
            except RuntimeError as exc:
                logger.error(f"status refresh reschedule failed: {exc}", exc_info=True)

            return

        _refresh_status(state=state)

    return _refresh


def _refresh_status(state: InteractiveState) -> None:
    """Refresh shell status, queued messages, and current agent context bindings"""

    shell = get_shell()

    if shell is not None:
        queue = getattr(state, "agent_queue", None)

        if queue is None:
            extra = ""
        else:
            extra = queue.status_text() or ""

        shell.set_status(build_status_line(state=state, extra=extra))
        queue = getattr(state, "agent_queue", None)

        if queue is not None and queue.current_kind is not None:
            queued = queue.pending_message_texts()
        else:
            queued = []

        shell.set_queued_messages(messages=queued)

    try:
        ctx = get_current_context()

        if ctx is not None:
            ctx.prompt_input = state.prompt_input
            ctx.refresh_status = _make_status_refresher(state=state)
            state.current_ctx = ctx
    except Exception as exc:
        logger.error(f"rebind ctx status failed: {exc}", exc_info=True)


def _ctrl_o_replay(state: InteractiveState) -> None:
    """Replay the current round with the requested tool-preview expansion state"""

    try:
        queue = getattr(state, "agent_queue", None)

        if queue is not None and queue.busy:
            return

        ctx = getattr(state, "current_ctx", None)

        if ctx is None:
            return

        store = getattr(ctx, "render_store", None)

        if store is None or len(store) == 0:
            return

        next_expanded = not is_expanded_preview()
        logger.debug(f"ctrl+o toggle: expand={next_expanded} items={len(store)}")
        clear_terminal()
        replay(store=store, expand=next_expanded)
        _refresh_status(state=state)
    except Exception as exc:
        logger.error(f"ctrl+o toggle failed: {exc}", exc_info=True)


async def _run_immediate_slash(
    state: InteractiveState,
    text: str,
    slash_lock: asyncio.Lock,
) -> None:
    """Run one immediate slash command while holding the overlay lock"""

    async with slash_lock:
        await _run_slash(state=state, text=text)


@click.command(name="cli")
@click.option("--model", "-m", default=None)
@click.option("--workdir", "-w", default=None)
@click.option("--resume", "-r", default=None)
@click.option(
    "--api",
    "-A",
    "api_provider",
    default=None,
    help="API provider (e.g. openai, anthropic). Activates the selected provider on startup",
)
def interactive(model, workdir, resume, api_provider):
    """Resolve startup configuration and run the interactive shell"""

    if api_provider:
        reload_providers()

        defn = get_definition(provider_id=api_provider)

        if not defn:
            console.print(
                f"[{t(role='error')}]{tr(key='boot.api_not_found', name=api_provider)}[/{t(role='error')}]"
            )
            console.print(f"[dim]{tr(key='boot.add_via_api')}[/dim]")
            return

        if config.get_active_api() == api_provider:
            saved_model = config.get_active_api_model()
        else:
            saved_model = ""

        if saved_model and defn.get_model_info(saved_model):
            api_model = saved_model
        else:
            api_model = defn.default_model

            if not api_model and defn.models:
                api_model = defn.models[0].id

        if not api_model:
            console.print(
                f"[{t(role='error')}]{tr(key='boot.no_models_for', name=api_provider)}[/{t(role='error')}]"
            )
            return

        config.set_active_api(provider_id=api_provider)
        config.set_active_api_model(model_id=api_model)

    if needs_onboarding():
        run_onboarding()
    elif not config.get_active_api():
        _ensure_default_provider()

    if model:
        model = _resolve_or_exit(name=model)
    else:
        model = config.get("model", config.TARGET_MODEL)

        resolved = app_models.resolve_model(name=model)

        if resolved:
            model = resolved
        else:
            model = config.TARGET_MODEL

    workdir = workdir or os.getcwd()
    cleanup_old_images()
    _start_data_cleanup()

    async def _run():
        """Run the interactive asyncio application"""

        loop = asyncio.get_running_loop()
        original_exception_handler = loop.get_exception_handler()

        def _quiet_exception_handler(loop, context):
            """Handle routine connection shutdown errors without noisy tracebacks"""

            exc = context.get("exception")

            if exc and isinstance(exc, (BrokenPipeError, ConnectionError, OSError)):
                logger.debug(f"event-loop connection closed: {exc}")
                return

            if original_exception_handler:
                original_exception_handler(loop, context)
            else:
                loop.default_exception_handler(context)

        loop.set_exception_handler(handler=_quiet_exception_handler)

        if resume:
            session = storage.load(session_id=resume)

            if not session:
                console.print(
                    f"[{t(role='error')}]{tr(key='boot.session_not_found', name=resume)}[/{t(role='error')}]"
                )
                return
        else:
            session = Session(working_dir=workdir)

        state = InteractiveState(
            session=session,
            msg_num=session.message_count,
            cur_model=model,
            workdir=workdir,
        )
        state._last_compress_round = session.compression_round_count

        runtime_logger_module.start_stall_monitor()

        try:
            api_id = config.get_active_api()
            api_model = config.get_active_api_model()
            api_session = create_api_session(provider_id=api_id, model_id=api_model)
            definition = get_definition(provider_id=api_id)

            if definition and api_model:
                model_info = definition.get_model_info(api_model)

                if model_info:
                    state.cur_model = model_info.display_name
                else:
                    state.cur_model = api_model
            elif api_model:
                state.cur_model = api_model

            resume_loaded = 0

            if resume and session.message_count > 0:
                resume_loaded = restore_api_session_history(session=session)
                state.msg_num = session.message_count

            state.agent_run = create_agent_run(
                provider_id=api_id,
                model_id=api_model,
                display_name=state.cur_model,
                working_directory=workdir,
                mode=state.mode_state["mode"],
                session=session,
                api_session=api_session,
            )

            n_lsp = 0

            try:
                n_lsp = init_lsp_from_config()
            except Exception as exc:
                logger.error(f"lsp init failed: {exc}", exc_info=True)

            n_mcp = 0
            mcp_tools = 0
            mcp_errors: list[tuple[str, str]] = []

            def _init_mcp_boot() -> tuple[int, int, list[tuple[str, str]]]:
                """Initialize MCP and summarize connected tools and errors"""

                try:
                    connected = init_mcp_from_config()
                    infos = list_mcp_servers()
                    tools = sum(
                        i.get("tool_count", 0) for i in infos if i.get("status") == "connected"
                    )
                    errors = [
                        (i["id"], i.get("error", "")) for i in infos if i.get("status") == "error"
                    ]
                    return connected, tools, errors
                except Exception as exc:
                    logger.error(f"mcp init failed: {exc}", exc_info=True)
                    return 0, 0, [("startup", str(exc))]

            mcp_boot_task = asyncio.create_task(
                asyncio.to_thread(_init_mcp_boot), name="mcp-startup"
            )

            update_fetch = asyncio.create_task(asyncio.to_thread(update_check), name="update-check")

            tg_bridge = get_bridge()
            tg_info = ""
            tg_warn = ""

            if config.get_telegram_enabled():
                tg_token = config.get_telegram_bot_token()
                tg_chat = config.get_telegram_chat_id()

                if tg_token and tg_chat:
                    try:
                        ok, info = await tg_bridge.start(
                            token=tg_token,
                            chat_id=int(tg_chat),
                        )

                        if ok:
                            tg_info = info
                            register_tg_menu(state=state)
                            await cmd_start(arg="", message=None)
                        else:
                            tg_warn = f"  [{t(role='warning')}]⚠ Telegram: {escape(info)}[/{t(role='warning')}]"
                    except Exception as exc:
                        tg_warn = f"  [{t(role='warning')}]⚠ Telegram: {escape(str(exc))}[/{t(role='warning')}]"
                        logger.error(f"tg start failed: {exc}", exc_info=True)
                else:
                    tg_warn = f"[dim]{tr(key='boot.telegram_enabled_not_configured')}[/dim]"

            with console.capture() as welcome_capture:
                _print_welcome(
                    model=state.cur_model,
                    session=session,
                    workdir=workdir,
                    n_lsp=n_lsp,
                    n_mcp=n_mcp,
                    mcp_tools=mcp_tools,
                    tg_info=tg_info,
                )

            welcome_text = welcome_capture.get()

            if welcome_text:
                console.print(welcome_text, end="", highlight=False, markup=False)

            set_welcome_capture(capture=welcome_text)

            if tg_warn:
                console.print(tg_warn)

            def _toggle_mode(new_mode):
                """Apply a prompt mode change to interactive state and context"""

                state.mode_state["mode"] = new_mode
                state.mode_state["changed"] = True
                ctx = get_current_context()

                if ctx:
                    ctx.mode = new_mode

                _refresh_status(state=state)

            shell = Shell(working_dir=workdir)
            shell.mode = state.mode_state.get("mode", "agent")
            shell.on_mode_toggle = _toggle_mode
            shell.on_ctrl_o = lambda: _ctrl_o_replay(state=state)

            state.prompt_input = InputPrompt(
                shell=shell,
            )
            state.prompt_input.session = state.session
            _set_activity_status(state=state, status="idle")
            register_event_loop(loop=asyncio.get_running_loop())

            queue = AgentQueue(
                run_turn=lambda texts: _run_turn(state=state, texts=texts, tg_bridge=tg_bridge),
                run_slash=lambda text: _run_slash(state=state, text=text),
                on_change=lambda: _refresh_status(state=state),
            )
            state.agent_queue = queue
            shell.on_edit_queued = queue.pop_next_message_for_edit

            _save_termios()

            with patch_stdout(raw=True):
                app_task = shell.start()

                if resume and resume_loaded:
                    try:
                        clear_terminal()
                        print_session_history(
                            session=session,
                            store=state.agent_run.context.render_store,
                        )
                    except Exception as exc:
                        logger.error(f"print_session_history failed: {exc}", exc_info=True)

                _refresh_status(state=state)

                unsubscribe_chatgpt_usage = subscribe_chatgpt_usage(
                    listener=lambda _snapshot: _refresh_status(state=state)
                )
                chatgpt_usage_task = asyncio.create_task(
                    refresh_connected_chatgpt_usage(), name="chatgpt-usage-startup"
                )
                update_offer = asyncio.create_task(
                    update_startup(fetch_task=update_fetch), name="update-offer"
                )

                n_mcp, mcp_tools, mcp_errors = await mcp_boot_task

                for server_id, error in mcp_errors:
                    shell.print_static(f"⚠ MCP/{server_id}: {escape(error)}")

                pumps = [
                    asyncio.create_task(
                        _tg_pump(state=state, tg_bridge=tg_bridge),
                        name="tg-pump",
                    ),
                    asyncio.create_task(_bg_pump(state=state), name="bg-pump"),
                ]
                queue.start()
                immediate_tasks: set[asyncio.Task] = set()
                slash_lock = asyncio.Lock()

                try:
                    while True:
                        kind, text = await shell.submissions.get()

                        if kind == SUBMIT_EOF:
                            break

                        if kind == SUBMIT_INTERRUPT:
                            interrupt_controller().escalate()
                            continue

                        if kind == SUBMIT_BG_RESUME:
                            if not any(i.text == _CMD_BG_RESUME for i in queue.pending):
                                queue.submit_slash(text=_CMD_BG_RESUME)

                            continue

                        if kind == SUBMIT_TG and text.startswith("/"):
                            kind = SUBMIT_SLASH

                        if kind == SUBMIT_SLASH:
                            command_name = text.strip().split(maxsplit=1)[0].lower()

                            if not is_immediate(name=command_name):
                                queue.submit_slash(text=text)
                                continue

                            immediate_task = asyncio.create_task(
                                _run_immediate_slash(
                                    state=state,
                                    text=text,
                                    slash_lock=slash_lock,
                                ),
                                name="slash-now",
                            )
                            immediate_tasks.add(immediate_task)
                            immediate_task.add_done_callback(_log_task_error)
                            immediate_task.add_done_callback(immediate_tasks.discard)
                            continue

                        if kind in (SUBMIT_USER, SUBMIT_TG):
                            if not isinstance(text, str) or not text.strip():
                                logger.warning(f"ignored empty submission: kind={kind}")
                                continue

                            if kind == SUBMIT_USER:
                                if tg_bridge.is_running:
                                    tg_bridge.begin_turn()

                                _mirror_user_to_tg(text=text, tg_bridge=tg_bridge)

                            _set_activity_status(state=state, status="working")
                            queue.submit_user(text=text)
                            continue
                finally:
                    unsubscribe_chatgpt_usage()
                    chatgpt_usage_task.cancel()
                    update_offer.cancel()

                    with contextlib.suppress(asyncio.CancelledError):
                        await chatgpt_usage_task

                    for task in pumps:
                        task.cancel()

                    for task in immediate_tasks:
                        task.cancel()

                    for task in (*pumps, *immediate_tasks, update_offer):
                        with contextlib.suppress(asyncio.CancelledError):
                            await task

                    await queue.stop()
                    await _stop_recap_tasks(state=state)
                    await _stop_memory_tasks(state=state)
                    await _stop_round_compress_task(state=state)
                    await stop_background_commit_tasks()
                    await stop_background_insights_tasks()

                    agent_run = getattr(state, "agent_run", None)

                    if agent_run is not None:
                        await agent_run.close()
                        await agent_run.runtime.close()

                    await shell.stop()

                    try:
                        await asyncio.wait_for(app_task, timeout=3)
                    except asyncio.TimeoutError:
                        logger.warning("shell application did not stop before timeout")

                    shell.print_exit_notice(
                        tr(
                            key="common.resume_hint",
                            cmd=paint(
                                text=f"python {sys.argv[0]} cli --resume {state.session.id}",
                                role="accent",
                                bold=True,
                            ),
                        )
                    )

        finally:
            storage.save(session=state.session)

            try:
                shutdown_mcp()
            except Exception as exc:
                logger.error(f"mcp shutdown failed: {exc}", exc_info=True)

            try:
                shutdown_lsp()
            except Exception as exc:
                logger.error(f"lsp shutdown failed: {exc}", exc_info=True)

            try:
                tg = get_bridge()

                if tg.is_running:
                    tg.send("🔴 <b>Agent</b> stopped")
                    await tg.stop()
            except Exception as exc:
                logger.error(f"tg stop failed: {exc}", exc_info=True)

            await runtime_logger_module.stop_stall_monitor_async()

    asyncio.run(_run())


def _mirror_user_to_tg(text: str, tg_bridge) -> None:
    """Mirror a submitted user message to the Telegram presenter when connected"""

    try:
        if tg_bridge.is_running:
            TelegramEventHandler(bridge=None).mirror_user(text=text)
    except Exception as exc:
        logger.error(f"tg mirror_user failed: {exc}", exc_info=True)


async def _run_turn(state: InteractiveState, texts: list[str], tg_bridge) -> None:
    """Execute one queued user turn and present its output through active sinks"""
    await _apply_pending_round_compress(state=state)

    try:
        mascot_hooks.turn_started()
    except Exception as exc:
        logger.debug(f"mascot turn-start hook failed: {exc}", exc_info=True)

    status = build_status_line(state=state)
    submitted_at = datetime.now().strftime("%H:%M:%S")

    for text in texts:
        state.prompt_input.echo_submitted(text, time_str=submitted_at)

    await asyncio.sleep(0)

    user = "\n".join(texts)
    _set_activity_status(state=state, status="working")
    state.msg_num += 1
    _maybe_launch_recap(state=state)
    message_images = state.prompt_input.get_and_clear_images()
    user_message = state.session.add_user_message(content=user, model=state.cur_model)

    try:
        set_session_terminal_title(session=state.session)
    except Exception as exc:
        logger.debug(f"terminal title update failed: {exc}", exc_info=True)

    if message_images:
        session_images = Path(state.session.dir) / "clipboard_images"
        fixed_images = []

        for image_path in message_images:
            image_path = Path(image_path)
            candidate = session_images / image_path.name

            if candidate.exists():
                fixed_images.append(candidate)
            else:
                fixed_images.append(image_path)

        message_images = fixed_images
        user_message.attachments = [
            {
                "path": str(image_path),
                "name": image_path.name,
                "mime": "image/png",
                "is_image": True,
            }
            for image_path in message_images
        ]

    try:
        agent_run = getattr(state, "agent_run", None)
        context = get_current_context()

        if agent_run is not None:
            context = agent_run.context

        if context is None:
            context = AgentContext(
                working_dir=state.workdir,
                mode=state.mode_state.get("mode", "agent"),
            )

        set_current_context(context=context)
        context.render_store.add_user(user, status=status, time_str=submitted_at)
    except Exception as exc:
        logger.error(f"failed to add user message to render store: {exc}", exc_info=True)

    _refresh_status(state=state)

    agent_message = user
    background_notifications: list[BackgroundTaskNotification] = []

    if has_pending_finished_anywhere():
        with use_result_cache(cache=state.agent_run.result_cache):
            background_notice, background_notifications = _partition_background_results(
                results=drain_finished_results_anywhere()
            )

        if background_notice:
            agent_message = f"{background_notice}\n\n{agent_message}"

        state.background_resume_blocked = False

    _, file_context_block, file_refs = expand_at_references(
        text=user,
        working_dir=state.workdir,
    )

    if file_context_block:
        ref_names = [reference.raw for reference in file_refs if not reference.error]
        files_str = ", ".join(ref_names[:5])

        if len(ref_names) > 5:
            files_str += "..."

        _static(renderable=f"[dim]▱ {tr(key='send.context_files', files=files_str)}[/dim]")
        agent_message = file_context_block + "\n\n" + agent_message

    if state.mode_state["changed"]:
        mode_notice = build_mode_switch_notice(mode=state.mode_state["mode"])
        agent_message = mode_notice + "\n\n" + agent_message
        state.mode_state["changed"] = False

    history_for_msg = None

    if state.pending_context:
        history_for_msg = state.pending_context
        state.pending_context = None

    is_cont = state.msg_num > 1
    presenter = RichAgentPresenter()

    if tg_bridge is not None and tg_bridge.is_running:
        tg_bridge.begin_turn()
        presenter = TelegramEventHandler(base=presenter)

    agent_run = getattr(state, "agent_run", None)

    if agent_run is not None:
        agent_run.replace_session(session=state.session)
        agent_run.mode = AgentMode(state.mode_state["mode"])
        agent_run.model = agent_run.model.__class__(
            provider_id=agent_run.model.provider_id,
            model_id=agent_run.model.model_id,
            display_name=state.cur_model,
        )
        coro = agent_run.execute_interactive(
            UserRequest(text=agent_message, images=tuple(message_images or ())),
            is_continuation=is_cont,
            history=history_for_msg,
            background_notifications=background_notifications,
            event_sink=presenter,
        )
    else:
        coro = gsagent.run_agent_interactive(
            user_message=agent_message,
            model=state.cur_model,
            working_dir=state.workdir,
            is_continuation=is_cont,
            session=state.session,
            history=history_for_msg,
            images=message_images or None,
            mode=state.mode_state["mode"],
            background_notifications=background_notifications,
            event_handler=presenter,
        )

    cancelled = False

    try:
        if agent_run is not None:
            state.last_elapsed, cancelled = await _run_with_interrupt(
                coroutine=coro,
                session=state.session,
                agent_context=agent_run.context,
            )
        else:
            state.last_elapsed, cancelled = await _run_with_interrupt(
                coroutine=coro,
                session=state.session,
            )

        if cancelled:
            state.background_resume_blocked = True
            _clear_goal(state=state)
            _set_activity_status(state=state, status="idle")
        else:
            if agent_run is not None:
                state.background_resume_blocked = not agent_run.context.waiting_for_background
            else:
                context = get_current_context()
                state.background_resume_blocked = (
                    context is None or not context.waiting_for_background
                )

            _set_activity_status(state=state, status="done")

        _notify_turn_done(elapsed=state.last_elapsed, cancelled=cancelled)

        if not cancelled:
            await _evaluate_completed_goal(state=state)

        if (
            not cancelled
            and not state.background_resume_blocked
            and has_pending_finished_anywhere()
        ):
            shell = get_shell()

            if shell is not None:
                shell.submissions.put_nowait((SUBMIT_BG_RESUME, None))

        try:
            mascot_hooks.turn_done(cancelled)
        except Exception as exc:
            logger.debug(f"mascot turn-done hook failed: {exc}", exc_info=True)
    except Exception as exc:
        _set_activity_status(state=state, status="idle")
        logger.error(f"interactive turn failed: {exc}", exc_info=True)
    finally:
        if tg_bridge is not None and tg_bridge.is_running:
            await tg_bridge.end_turn()

    if message_images:
        try:
            api_sess = get_api_session()

            if api_sess is not None and getattr(api_sess, "image_fallback", False):
                user_message.attachments = []
                logger.info("image fallback: photo removed from session history")
            elif api_sess is not None:
                cache = getattr(api_sess, "image_description_cache", {})

                for attachment in user_message.attachments:
                    description = cache.get(attachment.get("path", ""))

                    if description:
                        attachment["description"] = description
        except Exception as exc:
            logger.debug(f"image fallback history cleanup failed: {exc}", exc_info=True)

    _print_response_separator()

    _schedule_recap_output(state=state)
    await _maybe_auto_compress(state=state)
    await _apply_pending_round_compress(state=state)

    if getattr(state, "_tg_compress_requested", False):
        state._tg_compress_requested = False
        await _handle_tg_compress(state=state)

    _maybe_cleanup_memory(state=state)
    _refresh_status(state=state)


async def _run_slash(state: InteractiveState, text: str) -> None:
    """Execute one queued slash or internal queue command"""

    if text == _CMD_BG_RESUME:
        if state.background_resume_blocked:
            _refresh_status(state=state)
            return

        if await _resume_agent_for_background(state=state):
            _print_response_separator()
            _schedule_recap_output(state=state)

        _refresh_status(state=state)
        return

    if text.startswith(_CMD_TG_ACTION):
        await _apply_tg_action(state=state, action=text[len(_CMD_TG_ACTION) :])
        _refresh_status(state=state)
        return

    try:
        with console.capture() as _cap:
            act = await _handle_slash(
                cmd=text,
                model=state.cur_model,
                session=state.session,
            )
            await handle_slash_result(act=act, state=state)

        _captured = _cap.get()

        try:
            _ctx = get_current_context()

            if _ctx is not None and getattr(_ctx, "render_store", None) is not None:
                if getattr(act, "do_new", False):
                    _ctx.render_store.add(
                        "history_cleared",
                        {"timestamp": float(getattr(state, "history_cleared_at", 0.0) or 0.0)},
                    )
                elif getattr(act, "do_compress", False):
                    compression = state.session.latest_compression

                    if compression is None:
                        summary = ""
                    else:
                        summary = compression.summary

                    _ctx.render_store.add(
                        "compressed",
                        {
                            "timestamp": float(getattr(state, "compressed_at", 0.0) or 0.0),
                            "summary": summary,
                        },
                    )
                else:
                    _ctx.render_store.add(
                        "raw_console",
                        {
                            "command": text,
                            "output": _captured or "",
                        },
                    )
        except Exception as exc:
            logger.debug(f"store slash raw_console failed: {exc}", exc_info=True)
    finally:
        _refresh_status(state=state)


async def _tg_pump(state: InteractiveState, tg_bridge) -> None:
    """Forward accepted Telegram messages into the shared submission queue"""

    while True:
        queue = None

        if tg_bridge.is_running:
            queue = tg_bridge.incoming_queue

        if queue is None:
            await asyncio.sleep(1.0)
            continue

        try:
            msg = await asyncio.wait_for(queue.get(), timeout=1.0)
        except (TimeoutError, asyncio.TimeoutError):
            continue

        if not isinstance(msg, IncomingMessage):
            continue

        text = msg.text.strip()

        if not text:
            continue

        if text.startswith("__tg_action__:"):
            queue_obj = getattr(state, "agent_queue", None)

            if queue_obj is not None:
                queue_obj.submit_slash(text=_CMD_TG_ACTION + text.split(":", 1)[1])

            continue

        shell = get_shell()

        if shell is None:
            continue

        _static(
            renderable=f"\n  [bold {t(role='magenta')}]📱 TG[/bold {t(role='magenta')}]"
            f" [dim]@{escape(msg.username or str(msg.user_id))}:[/dim]"
            f" {escape(text[:200])}"
        )

        if not text.startswith("/"):
            try:
                tg_bridge.send("📨 <i>task received — working…</i>")
            except Exception as exc:
                logger.debug(f"tg ack send failed: {exc}", exc_info=True)

        shell.submissions.put_nowait((SUBMIT_TG, text))


async def _bg_pump(state: InteractiveState) -> None:
    """Queue one continuation when completed background work needs attention"""

    while True:
        shell = get_shell()
        event = get_finish_event()

        if shell is None or event is None:
            await asyncio.sleep(0.5)
            continue

        await event.wait()

        queue = getattr(state, "agent_queue", None)

        if (
            state.background_resume_blocked
            or (queue is not None and queue.busy)
            or not state.agent_run.context.waiting_for_background
            or not settings_get(key="background_autoresume", default=True)
            or not has_pending_finished_anywhere()
        ):
            clear_finish_event(force=True)
            continue

        clear_finish_event(force=True)
        shell.submissions.put_nowait((SUBMIT_BG_RESUME, None))


async def _apply_tg_action(state: InteractiveState, action: str) -> None:
    """Apply one serialized Telegram menu action through the turn queue"""
    bridge = get_bridge()

    try:
        if action == "new_chat":
            await _handle_new_chat(state=state)

            if bridge.is_running:
                bridge.send(f"<b>{tr(key='tgm.new_chat_done')}</b>")
        elif action == "compress":
            await _handle_compress(state=state)

            if bridge.is_running:
                bridge.send(tr(key="tgm.compress_done"))
        else:
            logger.warning(f"unknown tg action: {action}")
    except Exception as exc:
        logger.warning(f"tg action {action} failed: {exc}", exc_info=True)

        if bridge.is_running:
            bridge.send(f"❌ <i>tg action {action}: {exc}</i>")


async def _handle_tg_compress(state: InteractiveState) -> None:
    """Run history compression requested through Telegram"""

    try:
        await _handle_compress(state=state)
        bridge = get_bridge()

        if bridge.is_running:
            bridge.send("🗜 <b>History compressed</b>")
    except Exception as exc:
        logger.warning(f"tg compress failed: {exc}", exc_info=True)


def _maybe_cleanup_memory(state: InteractiveState) -> None:
    """Schedule long-term memory cleanup during the next idle interval"""

    if getattr(state, "memory_cleanup_started", False) or not memory_enabled():
        return

    try:
        if not cleanup_due():
            state.memory_cleanup_started = True
            return
    except Exception as exc:
        logger.debug(f"memory cleanup due-check failed: {exc}", exc_info=True)
        return

    state.memory_cleanup_started = True

    async def _run_cleanup() -> None:
        """Wait for queue idle state and run one memory cleanup pass"""

        try:
            while True:
                queue = getattr(state, "agent_queue", None)

                if queue is None or (
                    not queue.busy and not queue.pending and queue.current_kind is None
                ):
                    break

                await asyncio.sleep(0.15)

            _set_memory_cleanup_indicator(active=True)
            await maybe_cleanup_memories(working_dir=state.workdir)
        except Exception as exc:
            logger.debug(f"memory cleanup failed: {exc}", exc_info=True)
        finally:
            _set_memory_cleanup_indicator(active=False)

    try:
        task = asyncio.create_task(_run_cleanup(), name="memory-cleanup")
        state.memory_background_tasks.add(task)
        task.add_done_callback(state.memory_background_tasks.discard)
        task.add_done_callback(_log_task_error)
    except Exception as exc:
        logger.debug(f"memory cleanup launch failed: {exc}", exc_info=True)


def _maybe_launch_recap(state: InteractiveState) -> None:
    """Schedule a detached recap generation on each configured message interval"""

    if state.msg_num <= 0 or state.msg_num % 10 != 0:
        return

    try:
        transcript = state.session.build_compress_text()
    except Exception as exc:
        logger.debug(f"recap transcript build failed: {exc}", exc_info=True)
        return

    if not transcript.strip():
        return

    async def _run_recap() -> str:
        """Generate one recap text for the captured transcript"""

        try:
            return await api_recap(conversation_text=transcript)
        except Exception as exc:
            logger.debug(f"recap generation failed: {exc}", exc_info=True)
            return ""

    try:
        state.recap_task = asyncio.ensure_future(_run_recap())
        logger.info(f"recap launched at msg #{state.msg_num} session={state.session.id[:16]}")
    except Exception as exc:
        logger.debug(f"recap task launch failed: {exc}", exc_info=True)
        state.recap_task = None


def _schedule_recap_output(state: InteractiveState) -> None:
    """Detach recap delivery from the sequential turn worker"""
    generation_task = state.recap_task

    if generation_task is None:
        return

    state.recap_task = None

    async def _deliver() -> None:
        """Print the generated recap after the detached request completes"""

        try:
            text = await generation_task
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(f"recap await failed: {exc}", exc_info=True)
            return

        if not text or not text.strip():
            return

        ensure_static_blank()
        _static(renderable=f"[italic grey62]☷ {escape(text.strip())}[/italic grey62]")
        ensure_static_blank()

    try:
        output_task = asyncio.create_task(_deliver(), name="recap-output")
    except Exception as exc:
        logger.debug(f"recap output task launch failed: {exc}", exc_info=True)
        generation_task.cancel()
        return

    state.recap_background_tasks.update((generation_task, output_task))
    generation_task.add_done_callback(state.recap_background_tasks.discard)
    output_task.add_done_callback(state.recap_background_tasks.discard)
    output_task.add_done_callback(_log_task_error)


async def _stop_memory_tasks(state: InteractiveState) -> None:
    """Cancel periodic memory cleanup tasks during shutdown"""
    tasks = set(state.memory_background_tasks)
    state.memory_background_tasks.clear()

    for task in tasks:
        task.cancel()

    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            continue
        except Exception as exc:
            logger.error(f"memory cleanup task failed during shutdown: {exc}", exc_info=True)


async def _stop_recap_tasks(state: InteractiveState) -> None:
    """Cancel recap generation and delivery tasks during shutdown"""
    tasks = set(state.recap_background_tasks)

    if state.recap_task is not None:
        tasks.add(state.recap_task)

    state.recap_task = None
    state.recap_background_tasks.clear()

    for task in tasks:
        task.cancel()

    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            continue
        except Exception as exc:
            logger.error(f"recap task failed during shutdown: {exc}", exc_info=True)


async def _stop_round_compress_task(state: InteractiveState) -> None:
    """Cancel an active round-compression request during shutdown"""
    task = getattr(state, "_round_compress_task", None)
    state._round_compress_task = None
    state._round_compress_pending = None

    if task is None or task.done():
        return

    task.cancel()

    try:
        await task
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.error(f"round compression task failed during shutdown: {exc}", exc_info=True)


def _autoprune_profile() -> str | None:
    """Return the active LLM compression profile for the current API session"""

    try:
        api_session = get_api_session()
        llm = None

        if api_session is not None:
            llm = api_session.llm

        if feature_applies_to_llm(key="autoprune_safety_compress", llm=llm):
            return feature_profile(key="autoprune_safety_compress")

        return None
    except Exception as exc:
        logger.debug(f"autoprune profile resolution failed: {exc}", exc_info=True)
        return None


async def _generate_round_compress(
    state: InteractiveState,
    *,
    session_id: str,
    rounds: int,
    tail_index: int,
    history_text: str,
    compress_prompt: str,
) -> None:
    """Generate a round-compression summary outside the sequential turn queue"""

    try:
        compressed, compression_model = await api_compress_history(
            compress_prompt=compress_prompt,
            action="autoprune",
        )
        compressed = compressed.strip()

        if not compressed:
            logger.warning("round compress: empty summary, skipping")

            if getattr(state, "_round_compress_rounds", 0) == rounds:
                state._round_compress_rounds = 0

            return

        state._round_compress_pending = {
            "session_id": session_id,
            "rounds": rounds,
            "tail_index": tail_index,
            "history_text": history_text,
            "compressed": compressed,
            "model": compression_model,
        }
        await asyncio.sleep(0)
        queue = getattr(state, "agent_queue", None)

        if queue is None or not queue.busy:
            await _apply_pending_round_compress(state=state)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if getattr(state, "_round_compress_rounds", 0) == rounds:
            state._round_compress_rounds = 0

        logger.warning(f"round compress failed: {exc}", exc_info=True)
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='autoprune.round_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )
    finally:
        current = asyncio.current_task()

        if getattr(state, "_round_compress_task", None) is current:
            state._round_compress_task = None


async def _apply_pending_round_compress(state: InteractiveState) -> bool:
    """Apply a ready round-compression summary on a safe history boundary"""
    pending = getattr(state, "_round_compress_pending", None)

    if not pending:
        return False

    sess = state.session
    tail_index = int(pending["tail_index"])
    same_source = (
        sess.id == pending["session_id"]
        and tail_index > 0
        and len(sess.messages) >= tail_index
        and sess.build_compress_text(upto_index=tail_index) == pending["history_text"]
    )

    if not same_source:
        state._round_compress_pending = None

        if getattr(state, "_round_compress_rounds", 0) == int(pending["rounds"]):
            state._round_compress_rounds = 0

        logger.info("round compress: source history changed, dropping stale summary")
        return False

    state._round_compress_pending = None

    try:
        rounds = int(pending["rounds"])
        sess.compress_reset_partial(
            compressed_text=str(pending["compressed"]),
            tail_index=tail_index,
            model=str(pending["model"]),
        )
        storage.save(session=sess)
        await api_new_chat()
        restore_api_session_history(session=sess)
        state.pending_context = None
        state._last_compress_round = sess.compression_round_count
        state._round_compress_rounds = sess.compression_round_count
        logger.info(
            f"round compress applied: rounds={sess.compression_round_count} "
            f"tokens={sess.context_tokens}"
        )
        saved_chars = max(
            0,
            len(str(pending["history_text"])) - len(str(pending["compressed"])),
        )
        _static(
            renderable=f"[{t(role='success')}]✓[/{t(role='success')}] "
            f"{tr(key='autoprune.round_compress_done', rounds=rounds, saved=saved_chars)}"
        )
        _static(renderable="")

        try:
            mascot_hooks.notify_context(True)
        except Exception as exc:
            logger.debug(f"mascot context hook failed: {exc}", exc_info=True)

        return True
    except Exception as exc:
        if getattr(state, "_round_compress_rounds", 0) == int(pending["rounds"]):
            state._round_compress_rounds = 0

        logger.warning(f"round compress apply failed: {exc}", exc_info=True)
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='autoprune.round_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )
        return False


async def _maybe_auto_compress(state: InteractiveState) -> None:
    """Start LLM history compression when any configured threshold is reached"""

    try:
        profile = _autoprune_profile()

        if profile is None:
            return

        if not profile_get(profile=profile, key="autoprune_safety_compress", default=True):
            return

        sess = state.session
        rounds = sess.message_count
        ctx_tokens = sess.context_tokens
        every = int(
            profile_get(
                profile=profile,
                key="autoprune_compress_every_rounds",
                default=10,
            )
        )
        at_tokens = int(
            profile_get(
                profile=profile,
                key="autoprune_compress_at_tokens",
                default=200_000,
            )
        )
        safety_percent = int(
            profile_get(
                profile=profile,
                key="autoprune_safety_percent",
                default=90,
            )
        )
        ctx_limit = app_models.get_context_limit(model=state.cur_model)
        base_round = getattr(
            state,
            "_last_compress_round",
            sess.compression_round_count,
        )
        hit_rounds = (rounds - base_round) >= every
        hit_tokens = ctx_tokens >= at_tokens
        hit_percent = False

        if ctx_limit > 0:
            hit_percent = ctx_tokens / ctx_limit >= safety_percent / 100

        if not (hit_rounds or hit_tokens or hit_percent):
            return

        if rounds == getattr(state, "_round_compress_rounds", 0):
            return

        task = getattr(state, "_round_compress_task", None)

        if task is not None and not task.done():
            return

        if getattr(state, "_round_compress_pending", None) is not None:
            return

        logger.info(
            f"auto-compress trigger: session={sess.id[:16]} rounds={rounds} "
            f"tokens={ctx_tokens} hit_rounds={hit_rounds} hit_tokens={hit_tokens} "
            f"hit_percent={hit_percent}"
        )
        _static(
            renderable=f"[dim]⚙︎ {tr(key='autoprune.round_compress_start', n=rounds)}[/dim]"
        )

        tail_index = sess.tail_split_index(keep_recent_rounds=4)

        if tail_index <= 0:
            tail_index = len(sess.messages)

        if tail_index <= 0:
            return

        history_text = sess.build_compress_text(upto_index=tail_index)

        if not history_text.strip():
            return

        state._round_compress_rounds = rounds
        state._round_compress_task = asyncio.create_task(
            _generate_round_compress(
                state=state,
                session_id=sess.id,
                rounds=rounds,
                tail_index=tail_index,
                history_text=history_text,
                compress_prompt=f"{COMPRESS_PROMPT}\n\n{history_text}",
            ),
            name=f"autoprune-compress-{rounds}",
        )

    except Exception as exc:
        logger.warning(f"auto-compress failed: {exc}", exc_info=True)
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='send.auto_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )


def _clear_goal(state: InteractiveState) -> None:
    """Remove the active goal from state and the terminal"""
    state.goal = None
    state.goal_view = None
    shell = get_shell()

    if shell is not None:
        shell.set_goal(text="")


async def _continue_goal_work(state: InteractiveState, evaluation: GoalEvaluation) -> bool:
    """Continue the main agent with evaluator findings"""
    goal = state.goal

    if goal is None:
        return False

    notice = (
        "[SYSTEM NOTIFICATION - GOAL EVALUATION]\n"
        "This is an automated evaluator report, not user input. Address every finding and continue "
        "working toward the active goal. Do not stop until the evaluator accepts the result\n\n"
        f"ACTIVE GOAL:\n{goal.text}\n\n{evaluation.report}"
    )
    state.session.add_system_message(content=notice, model=goal.model_id)
    state.msg_num += 1
    presenter = RichAgentPresenter()
    bridge = get_bridge()

    if bridge.is_running:
        bridge.begin_turn()
        presenter = TelegramEventHandler(base=presenter)

    agent_run = state.agent_run
    agent_run.replace_session(session=state.session)
    coroutine = agent_run.execute_interactive(
        request=UserRequest(text=notice),
        is_continuation=True,
        event_sink=presenter,
    )
    cancelled = False

    try:
        state.last_elapsed, cancelled = await _run_with_interrupt(
            coroutine=coroutine,
            session=state.session,
            agent_context=agent_run.context,
        )
    finally:
        if bridge.is_running:
            await bridge.end_turn()

    if cancelled:
        state.background_resume_blocked = True
        _clear_goal(state=state)
        return False

    state.background_resume_blocked = not agent_run.context.waiting_for_background
    return True


async def _evaluate_completed_goal(state: InteractiveState) -> None:
    """Evaluate final work and continue until acceptance or background waiting"""
    if state.goal is None or state.goal_evaluating:
        return

    if state.agent_run.context.waiting_for_background:
        return

    state.goal_evaluating = True

    try:
        while state.goal is not None and not state.agent_run.context.waiting_for_background:
            goal = state.goal
            assistant_result = ""

            for message in reversed(state.session.messages):
                if message.role == "assistant":
                    assistant_result = message.content
                    break

            _set_activity_status(state=state, status="working")
            buffer = None

            if state.goal_view is not None:
                buffer = state.goal_view.begin_evaluation()

            try:
                evaluation = await evaluate_goal(
                    goal=goal,
                    working_dir=state.workdir,
                    assistant_result=assistant_result,
                    buffer=buffer,
                )
            except Exception as exc:
                logger.error(f"goal evaluation failed: {exc}", exc_info=True)
                if state.goal_view is not None:
                    state.goal_view.set_error(error=str(exc))

                ensure_static_blank()
                _static(
                    renderable=f"[{t(role='error')}]✗ {tr(key='goal.evaluation_failed', error=str(exc))}[/{t(role='error')}]"
                )
                ensure_static_blank()
                return

            if state.goal_view is not None:
                state.goal_view.set_verdict(verdict=evaluation.verdict)

            if evaluation.verdict == "PASS":
                _clear_goal(state=state)
                _set_activity_status(state=state, status="done")
                return

            continued = await _continue_goal_work(
                state=state,
                evaluation=evaluation,
            )

            if not continued or state.agent_run.context.waiting_for_background:
                return
    finally:
        state.goal_evaluating = False
        _refresh_status(state=state)


async def _resume_agent_for_background(state: InteractiveState) -> bool:
    """Run a continuation turn for newly completed background work"""
    clear_finish_event()

    with use_result_cache(cache=state.agent_run.result_cache):
        notice, background_notifications = _partition_background_results(
            results=drain_finished_results_anywhere()
        )

    if not notice and not background_notifications:
        return False

    _set_activity_status(state=state, status="working")
    state.msg_num += 1

    if notice:
        state.session.add_system_message(content=notice, model=state.cur_model)

    try:
        set_session_terminal_title(session=state.session)
    except Exception as exc:
        logger.debug(f"terminal title update failed: {exc}", exc_info=True)

    try:
        agent_run = getattr(state, "agent_run", None)
        context = get_current_context()

        if agent_run is not None:
            context = agent_run.context

        if context is not None:
            set_current_context(context=context)
    except Exception as exc:
        logger.debug(f"bg-resume render_store add_user failed: {exc}", exc_info=True)

    presenter = RichAgentPresenter()
    tg_bridge = get_bridge()

    if tg_bridge.is_running:
        tg_bridge.begin_turn()
        presenter = TelegramEventHandler(base=presenter)

    agent_run = getattr(state, "agent_run", None)

    if agent_run is not None:
        agent_run.replace_session(session=state.session)
        agent_run.mode = AgentMode(state.mode_state["mode"])
        coro = agent_run.execute_interactive(
            UserRequest(text=notice),
            is_continuation=True,
            background_resume=True,
            background_notifications=background_notifications,
            event_sink=presenter,
        )
    else:
        coro = gsagent.run_agent_interactive(
            user_message=notice,
            model=state.cur_model,
            working_dir=state.workdir,
            is_continuation=True,
            session=state.session,
            mode=state.mode_state["mode"],
            background_resume=True,
            background_notifications=background_notifications,
            event_handler=presenter,
        )

    if agent_run is not None:
        agent_context = agent_run.context
    else:
        agent_context = None

    try:
        state.last_elapsed, cancelled = await _run_with_interrupt(
            coroutine=coro,
            session=state.session,
            agent_context=agent_context,
        )

        if cancelled:
            state.background_resume_blocked = True
            _clear_goal(state=state)
            _set_activity_status(state=state, status="idle")
        else:
            if agent_run is not None:
                state.background_resume_blocked = not agent_run.context.waiting_for_background
            else:
                context = get_current_context()
                state.background_resume_blocked = (
                    context is None or not context.waiting_for_background
                )

            _set_activity_status(state=state, status="done")

        _notify_turn_done(elapsed=state.last_elapsed, cancelled=cancelled)

        if not cancelled:
            await _evaluate_completed_goal(state=state)

        if (
            not cancelled
            and not state.background_resume_blocked
            and has_pending_finished_anywhere()
        ):
            shell = get_shell()

            if shell is not None:
                shell.submissions.put_nowait((SUBMIT_BG_RESUME, None))
    except Exception as exc:
        logger.error(f"background-resume turn failed: {exc}", exc_info=True)
        _set_activity_status(state=state, status="idle")
    finally:
        if tg_bridge.is_running:
            await tg_bridge.end_turn()

    return True
