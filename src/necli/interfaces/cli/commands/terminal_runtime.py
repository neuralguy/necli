import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from traceback import format_exception
from typing import Literal

from prompt_toolkit.patch_stdout import patch_stdout
from rich.text import Text

from necli.core.ports.update import UpdateService
from necli.interfaces.cli.commands.agent_presentation import restore_session_plan
from necli.interfaces.cli.commands.helpers import (
    _build_welcome_panel,
    _print_welcome,
    _save_termios,
)
from necli.interfaces.cli.commands.mentor import Mentor, _resolve_saved_model
from necli.interfaces.cli.commands.slash_handler import _handle_new_chat
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.commands.update_ui import startup_check
from necli.interfaces.cli.ui.agent.mentor_view import MentorView
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.replay import (
    clear_terminal,
    print_session_history_async,
    replay_async,
    set_welcome_capture,
)
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.mascot_hooks import MascotHooks
from necli.interfaces.cli.ui.overlays import paint
from necli.interfaces.cli.ui.prompt import InputPrompt
from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.shared.localization import Localization


@dataclass(frozen=True)
class TerminalCallbacks:
    """Supply terminal turn and presentation operations to the lifecycle"""

    turn: Callable
    slash: Callable
    immediate_slash: Callable
    telegram_pump: Callable
    background_pump: Callable
    refresh_status: Callable
    activity: Callable
    replay: Callable
    task_done: Callable
    stop_recap: Callable
    stop_compression: Callable
    refresh_appearance: Callable
    prepare: Callable | None = None
    cleanup_images: Callable | None = None
    shell_command: Callable | None = None


async def run_terminal(*, model, workdir, resume, console, callbacks, background_command, resume_command, lifecycle, initialize_state: Callable, make_shell: Callable, updates: UpdateService, history_start: int | Literal["tail"] | None = 0):
    """Run a composed terminal session and release its owned resources"""
    initialized = None
    state = None
    bridge = None
    update_task = None
    shell_scope = None

    try:
        cleanup_images = getattr(callbacks, "cleanup_images", None)
        if cleanup_images is not None:
            cleanup_images()
        initialized = initialize_state(model=model, workdir=workdir, resume=resume, console=console, lifecycle=lifecycle)

        if initialized is None:
            return

        state, restored = initialized
        localization = Localization(settings=state.frontend_services.settings)
        bridge = state.telegram_bridge
        shell = None

        if bridge is not None:
            def topic_busy() -> bool:
                """Prevent active topic removal while terminal work owns the session"""
                queue = state.agent_queue
                return bridge.agent_busy or state.agent_run.runtime.background.running() or (queue is not None and (queue.busy or bool(queue.pending)))

            bridge.topic_busy = topic_busy
            bridge.reset_active_topic = partial(_handle_new_chat, state=state)

        lsp_count, mcp_count = await lifecycle.start()

        providers = state.frontend_services.providers
        usage_providers = tuple(provider.descriptor.id for provider in providers.list_providers() if provider.descriptor.capabilities.usage_reporting and provider.authenticated)
        lifecycle.start_maintenance(provider_service=providers, provider_ids=usage_providers, update_check=updates.check)
        update_task = lifecycle.maintenance.task(name="update-check")
        telegram_info = ""

        if state.frontend_services.settings.get(key="telegram_enabled", default=False):
            if bridge is None:
                console.print("[yellow]Telegram integration is not composed for this terminal run[/yellow]")
            else:
                try:
                    started, info = await bridge.set_enabled(enabled=True)

                    if started:
                        telegram_info = info
                        bridge.send(text=localization.t(key="tgm.agent_started"), bypass_silent=True)
                    else:
                        state.frontend_services.diagnostics.record(
                            level="warning", event_name="terminal.telegram_start_failed",
                            message="Telegram startup failed",
                            values={"error": info},
                        )
                except Exception as error:
                    state.frontend_services.diagnostics.record(
                        level="error", event_name="terminal.telegram_start_failed",
                        message="Telegram startup failed",
                        values={"error": str(error), "error_type": type(error).__name__, "traceback": "".join(format_exception(error))},
                    )

        settings = state.frontend_services.settings

        def welcome_args() -> dict:
            return dict(
                model=state.cur_model, session=state.session, workdir=workdir,
                n_lsp=lsp_count, n_mcp=mcp_count, tg_info=telegram_info,
                colors=partial(t, settings=settings), active_api=settings.get(key="active_api", default=""),
            )

        with console.capture() as captured:
            _print_welcome(
                **welcome_args(), localization=localization, diagnostics=state.agent_run.runtime.diagnostics,
            )

        welcome = captured.get()

        if welcome:
            console.print(welcome, end="", highlight=False, markup=False)

        set_welcome_capture(capture=welcome, projection=state.projection)
        state.welcome_meta = {"n_lsp": lsp_count, "n_mcp": mcp_count, "tg_info": telegram_info}
        shell = make_shell(working_dir=workdir)
        shell_scope = bind_shell(shell=shell)
        state.shell = shell
        state.projection.latex_converter = getattr(shell.ui, "latex_converter", None)
        state.mascot_hooks = MascotHooks(shell=shell)
        shell.check_slow_response = state.mascot_hooks.check_slow_response
        shell.mode = state.frontend_runtime.mode
        shell.on_mode_toggle = lambda mode: state.frontend_runtime.set_mode(mode=mode)
        shell.on_ctrl_o = lambda: callbacks.replay(state=state)

        async def redraw_theme() -> None:
            previous_replay = getattr(state, "_history_replay_task", None)
            if previous_replay is not None and not previous_replay.done():
                await previous_replay

            projection = state.projection
            panel = _build_welcome_panel(**welcome_args(), localize=localization.t)
            welcome = shell.bridge.to_ansi(panel, shell.app.output.get_size().columns).rstrip("\n")
            set_welcome_capture(capture=f"\n{welcome}\n\n", projection=projection)
            expanded = projection.expanded_preview
            budget = settings.get(key="limits.expanded_replay_chars" if expanded else "limits.compact_replay_chars")
            store = projection.stream.snapshot_history() if state.agent_queue.busy else projection.render_store
            with use_cli_projection(projection=projection):
                await replay_async(store=store, expand=expanded, max_chars=budget, redraw=True)
            callbacks.refresh_status(state=state)

        shell.on_theme_change = redraw_theme
        prepare = getattr(callbacks, "prepare", None)
        if prepare is not None:
            prepare(state=state, shell=shell)

        if state.frontend_services.settings.get(key="mentor_enabled", default=False):
            mentor = _resolve_saved_model(services=state.frontend_services)

            if mentor is not None:
                provider_id, model_id, label = mentor
                state.mentor = Mentor(provider_id=provider_id, model_id=model_id, model_label=label)
                state.mentor_view = MentorView(
                    text=label, model_label=label, shell=shell,
                    control_factory=state.mentor_control_factory,
                )
                shell.set_mentor(text=label, open_fn=state.mentor_view.open, status=state.mentor_view.status)

        state.prompt_input = InputPrompt(
            shell=shell, ui=shell.ui, diagnostics=state.agent_run.runtime.diagnostics,
            session_location=state.frontend_services.sessions.location,
        )
        state.prompt_input.session = state.session
        callbacks.activity(state=state, status="idle")
        telegram_start = None

        if bridge is not None:
            telegram_start = bridge.begin_queued_message

        queue = AgentQueue(on_telegram_start=telegram_start, run_turn=lambda texts: callbacks.turn(state=state, texts=texts, tg_bridge=bridge), run_telegram_turn=lambda texts, attachments=(): callbacks.turn(state=state, texts=texts, tg_bridge=bridge, from_telegram=True, attachments=attachments), run_slash=lambda text: callbacks.slash(state=state, text=text), on_change=lambda: callbacks.refresh_status(state=state), localization=localization, diagnostics=state.agent_run.runtime.diagnostics, is_waiting=lambda: state.agent_run.context.waiting_for_background, on_error=lambda exc: shell.print_block(renderable=Text(f"Agent error: {type(exc).__name__}: {exc}", style=t(role="error", settings=state.frontend_services.settings))))
        state.agent_queue = queue

        if bridge is not None:
            bridge.is_message_pending = queue.is_telegram_pending
            bridge.cancel_pending_message = queue.cancel_telegram
            bridge.cancel_active_turn = state.interrupt_controller.cancel_active_turn

        shell.on_edit_queued = queue.pop_next_message_for_edit
        _save_termios(diagnostics=state.agent_run.runtime.diagnostics)
        unsubscribers = []
        pumps = []
        offer = None
        adapter = None

        with patch_stdout(raw=True):
            app_task = shell.start()

            try:
                if resume and restored:
                    clear_terminal()
                    await print_session_history_async(session=state.session, store=state.projection.render_store, projection=state.projection, start_index=history_start)
                    restore_session_plan(state=state)

                callbacks.refresh_status(state=state)
                providers = state.frontend_services.providers

                for provider_id in usage_providers:
                    unsubscribers.append(providers.subscribe_usage(provider_id=provider_id, listener=lambda snapshot: callbacks.refresh_status(state=state)))

                offer = asyncio.create_task(
                    coro=startup_check(
                        fetch_task=update_task, shell=shell, ui=shell.ui, updates=updates,
                        diagnostics=state.agent_run.runtime.diagnostics,
                    ),
                    name="update-offer",
                )
                pumps = [asyncio.create_task(coro=callbacks.background_pump(state=state), name="bg-pump")]
                if bridge is not None:
                    pumps.append(asyncio.create_task(coro=callbacks.telegram_pump(state=state, tg_bridge=bridge), name="tg-pump"))
                queue.start()
                slash_lock = asyncio.Lock()

                telegram_queued = None
                telegram_may_resume = None

                if bridge is not None:
                    telegram_queued = bridge.schedule_queue_notice
                    telegram_may_resume = bridge.in_active_topic

                adapter = InteractiveAdapter(shell=shell, queue=queue, background_command=background_command, run_immediate=lambda *, text: callbacks.immediate_slash(state=state, text=text, slash_lock=slash_lock), interrupt=state.interrupt_controller.escalate, mark_working=lambda: callbacks.activity(state=state, status="working"), on_task_done=lambda task: callbacks.task_done(task, state=state), refresh_appearance=callbacks.refresh_appearance, on_telegram_queued=telegram_queued, telegram_may_resume=telegram_may_resume, run_shell=lambda *, command: callbacks.shell_command(state=state, command=command))
                await adapter.run()
            finally:
                for unsubscribe in unsubscribers:
                    unsubscribe()

                tasks = list(pumps)

                if offer is not None:
                    tasks.append(offer)

                if adapter is not None:
                    tasks.extend(adapter.immediate_tasks)

                for task in tasks:
                    task.cancel()

                for task in tasks:
                    with suppress(asyncio.CancelledError):
                        await task

                await queue.stop()
                await callbacks.stop_recap(state=state)
                await callbacks.stop_compression(state=state)
                await state.insights_tasks.close()
                await shell.stop()

                try:
                    await asyncio.wait_for(fut=app_task, timeout=3)
                except TimeoutError:
                    state.frontend_services.diagnostics.record(
                        level="warning", event_name="terminal.shell_stop_timeout",
                        message="Shell application did not stop before timeout",
                        values={"timeout_seconds": 3},
                    )

                shell.print_exit_notice(text=localization.t(key="common.resume_hint", cmd=paint(text=f"{resume_command} {state.session.id}", role="accent", bold=True, settings=state.frontend_services.settings)))
    finally:
        if shell_scope is not None:
            reset_shell(token=shell_scope)
        if state is None:
            await lifecycle.close()
        else:
            try:
                if update_task is not None and not update_task.done():
                    update_task.cancel()

                    with suppress(asyncio.CancelledError):
                        await update_task
            finally:
                try:
                    state.frontend_services.sessions.save(session=state.session)
                finally:
                    try:
                        await state.agent_run.close()
                    finally:
                        try:
                            if bridge is not None and bridge.is_running:
                                bridge.send(text=localization.t(key="tgm.agent_stopped"), bypass_silent=True)
                            if getattr(state, "telegram_frontend", None) is not None:
                                await state.telegram_frontend.close()
                            elif bridge is not None and bridge.is_running:
                                await bridge.stop()
                        finally:
                            await lifecycle.close()
