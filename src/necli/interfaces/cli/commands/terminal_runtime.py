import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from traceback import format_exception

from prompt_toolkit.patch_stdout import patch_stdout
from rich.markup import escape
from rich.text import Text

from necli.core.ports.update import UpdateService
from necli.interfaces.cli.commands.agent_queue import AgentQueue
from necli.interfaces.cli.commands.helpers import _print_welcome, _save_termios
from necli.interfaces.cli.commands.mentor import Mentor, _resolve_saved_model
from necli.interfaces.cli.commands.slash_handler import stop_background_commit_tasks
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.commands.update_ui import startup_check
from necli.interfaces.cli.ui.agent.mentor_view import MentorView
from necli.interfaces.cli.ui.agent.replay import (
    clear_terminal,
    print_session_history,
    set_welcome_capture,
)
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.mascot_hooks import MascotHooks
from necli.interfaces.cli.ui.overlays import paint
from necli.interfaces.cli.ui.prompt import InputPrompt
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
    mirror_user: Callable
    task_done: Callable
    stop_recap: Callable
    stop_compression: Callable
    prepare: Callable | None = None
    cleanup_images: Callable | None = None


async def run_terminal(
    *,
    model,
    workdir,
    resume,
    console,
    callbacks,
    background_command,
    resume_command,
    lifecycle,
    initialize_state: Callable,
    make_shell: Callable,
    updates: UpdateService,
):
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
        initialized = initialize_state(
            model=model, workdir=workdir, resume=resume, console=console, lifecycle=lifecycle
        )

        if initialized is None:
            return

        state, restored = initialized
        localization = Localization(settings=state.frontend_services.settings)
        bridge = state.telegram_bridge
        shell = None
        lsp_count, mcp_count = await lifecycle.start()
        tool_count = sum(
            server["tool_count"]
            for server in lifecycle.integrations.mcp_status()
            if server["status"] == "connected"
        )

        providers = state.frontend_services.providers
        usage_providers = tuple(
            provider.descriptor.id
            for provider in providers.list_providers()
            if provider.descriptor.capabilities.usage_reporting and provider.authenticated
        )
        lifecycle.start_maintenance(
            working_directory=workdir,
            provider_service=providers,
            provider_ids=usage_providers,
            update_check=updates.check,
        )
        update_task = lifecycle.maintenance.task(name="update-check")
        telegram_info = ""

        if state.frontend_services.settings.get(key="telegram_enabled", default=False):
            token = state.frontend_services.settings.get(key="telegram_bot_token", default="")
            chat = state.frontend_services.settings.get(key="telegram_chat_id", default="")

            if token and chat and bridge is None:
                console.print(
                    "[yellow]Telegram integration is not composed for this terminal run[/yellow]"
                )
            elif token and chat:
                try:
                    started, telegram_info = await bridge.start(token=token, chat_id=int(chat))
                except Exception as error:
                    state.frontend_services.diagnostics.record(
                        level="error",
                        event_name="terminal.telegram_start_failed",
                        message="Telegram startup failed",
                        values={
                            "error": str(error),
                            "error_type": type(error).__name__,
                            "traceback": "".join(format_exception(error)),
                        },
                    )
                    started = False
                    telegram_info = str(error)

                if started:
                    if state.telegram_on_connected is not None:
                        await state.telegram_on_connected()
                else:
                    console.print(
                        f"[{t(role='warning', settings=state.frontend_services.settings)}]Telegram: {escape(telegram_info)}[/{t(role='warning', settings=state.frontend_services.settings)}]"
                    )
            else:
                console.print(localization.t(key="boot.telegram_enabled_not_configured"))

        with console.capture() as captured:
            _print_welcome(
                model=state.cur_model,
                session=state.session,
                workdir=workdir,
                n_lsp=lsp_count,
                n_mcp=mcp_count,
                mcp_tools=tool_count,
                tg_info=telegram_info,
                sessions=state.frontend_services.sessions,
                localization=localization,
                diagnostics=state.agent_run.runtime.diagnostics,
                colors=partial(t, settings=state.frontend_services.settings),
                active_api=state.frontend_services.settings.get(key="active_api", default=""),
            )

        welcome = captured.get()

        if welcome:
            console.print(welcome, end="", highlight=False, markup=False)

        set_welcome_capture(capture=welcome, projection=state.projection)
        state.welcome_meta = {
            "n_lsp": lsp_count,
            "n_mcp": mcp_count,
            "mcp_tools": tool_count,
            "tg_info": telegram_info,
        }
        shell = make_shell(working_dir=workdir)
        shell_scope = bind_shell(shell=shell)
        state.shell = shell
        state.projection.latex_converter = getattr(shell.ui, "latex_converter", None)
        state.mascot_hooks = MascotHooks(shell=shell)
        shell.check_slow_response = state.mascot_hooks.check_slow_response
        shell.mode = state.frontend_runtime.mode
        shell.on_mode_toggle = lambda mode: state.frontend_runtime.set_mode(mode=mode)
        shell.on_ctrl_o = lambda: callbacks.replay(state=state)
        prepare = getattr(callbacks, "prepare", None)
        if prepare is not None:
            prepare(state=state, shell=shell)

        if state.frontend_services.settings.get(key="mentor_enabled", default=False):
            mentor = _resolve_saved_model(services=state.frontend_services)

            if mentor is not None:
                provider_id, model_id, label = mentor
                state.mentor = Mentor(provider_id=provider_id, model_id=model_id, model_label=label)
                state.mentor_view = MentorView(
                    text=label,
                    model_label=label,
                    shell=shell,
                    control_factory=state.mentor_control_factory,
                )
                shell.set_mentor(
                    text=label, open_fn=state.mentor_view.open, status=state.mentor_view.status
                )

        state.prompt_input = InputPrompt(
            shell=shell,
            ui=shell.ui,
            diagnostics=state.agent_run.runtime.diagnostics,
        )
        state.prompt_input.session = state.session
        callbacks.activity(state=state, status="idle")
        queue = AgentQueue(
            run_turn=lambda texts: callbacks.turn(state=state, texts=texts, tg_bridge=bridge),
            run_telegram_turn=lambda texts: callbacks.turn(
                state=state, texts=texts, tg_bridge=bridge, input_prefix="📱 "
            ),
            run_slash=lambda text: callbacks.slash(state=state, text=text),
            on_change=lambda: callbacks.refresh_status(state=state),
            localization=localization,
            diagnostics=state.agent_run.runtime.diagnostics,
            on_error=lambda exc: shell.print_block(
                renderable=Text(f"Agent error: {type(exc).__name__}: {exc}", style="red")
            ),
        )
        state.agent_queue = queue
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
                    print_session_history(
                        session=state.session,
                        store=state.projection.render_store,
                        projection=state.projection,
                    )

                callbacks.refresh_status(state=state)
                providers = state.frontend_services.providers

                for provider_id in usage_providers:
                    unsubscribers.append(
                        providers.subscribe_usage(
                            provider_id=provider_id,
                            listener=lambda snapshot: callbacks.refresh_status(state=state),
                        )
                    )

                offer = asyncio.create_task(
                    coro=startup_check(
                        fetch_task=update_task,
                        shell=shell,
                        ui=shell.ui,
                        updates=updates,
                        diagnostics=state.agent_run.runtime.diagnostics,
                    ),
                    name="update-offer",
                )
                pumps = [
                    asyncio.create_task(coro=callbacks.background_pump(state=state), name="bg-pump")
                ]
                if bridge is not None:
                    pumps.append(
                        asyncio.create_task(
                            coro=callbacks.telegram_pump(state=state, tg_bridge=bridge),
                            name="tg-pump",
                        )
                    )
                queue.start()
                slash_lock = asyncio.Lock()

                def mirror_submission(*, text):
                    """Mirror a terminal submission before serial execution"""
                    if bridge is not None and bridge.is_running:
                        bridge.begin_turn()

                    if bridge is not None:
                        callbacks.mirror_user(text=text, tg_bridge=bridge, state=state)

                adapter = InteractiveAdapter(
                    shell=shell,
                    queue=queue,
                    background_command=background_command,
                    run_immediate=lambda *, text: callbacks.immediate_slash(
                        state=state, text=text, slash_lock=slash_lock
                    ),
                    interrupt=state.interrupt_controller.escalate,
                    mirror_user=mirror_submission,
                    mark_working=lambda: callbacks.activity(state=state, status="working"),
                    on_task_done=lambda task: callbacks.task_done(task, state=state),
                )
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
                await stop_background_commit_tasks(state=state)
                await state.insights_tasks.close()
                await shell.stop()

                try:
                    await asyncio.wait_for(fut=app_task, timeout=3)
                except TimeoutError:
                    state.frontend_services.diagnostics.record(
                        level="warning",
                        event_name="terminal.shell_stop_timeout",
                        message="Shell application did not stop before timeout",
                        values={"timeout_seconds": 3},
                    )

                shell.print_exit_notice(
                    text=localization.t(
                        key="common.resume_hint",
                        cmd=paint(
                            text=f"{resume_command} {state.session.id}",
                            role="accent",
                            bold=True,
                            settings=state.frontend_services.settings,
                        ),
                    )
                )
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
                                bridge.send(text="Agent stopped")
                            if getattr(state, "telegram_frontend", None) is not None:
                                await state.telegram_frontend.close()
                            elif bridge is not None and bridge.is_running:
                                await bridge.stop()
                        finally:
                            await lifecycle.close()
