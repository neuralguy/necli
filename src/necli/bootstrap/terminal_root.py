from __future__ import annotations

import os
from dataclasses import replace
from functools import partial
from pathlib import Path
from uuid import uuid4

from rich.console import Console

import necli.infrastructure.providers.model_catalog as model_catalog
from necli.application.agent.subagents.control import SubagentControl
from necli.application.telegram_pool import TelegramPoolService
from necli.application.tools.service import ToolService
from necli.bootstrap.headless_root import create_runtime_composition
from necli.bootstrap.interactive_bootstrap import TerminalBootstrap
from necli.bootstrap.mentor import make_mentor_session_factory
from necli.bootstrap.run_tools import _handler_directory
from necli.bootstrap.terminal_actions import bind_terminal_actions
from necli.bootstrap.terminal_launcher import bind_interactive_invocation
from necli.bootstrap.terminal_shell import bind_terminal_shell
from necli.core.models.mode import AgentMode
from necli.core.ports.events import NullEventSink
from necli.infrastructure.configuration.frontend import DisplaySettingsAdapter
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import BASE_DIR
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.shell import ShellTool, shell_environment
from necli.infrastructure.update import RepositoryUpdateService
from necli.interfaces.cli.commands.activity_display import (
    _ctrl_o_replay,
    _log_task_error,
    _mirror_user_to_tg,
    _refresh_status,
    _set_activity_status,
)
from necli.interfaces.cli.commands.command_dispatch import _run_immediate_slash, _run_slash
from necli.interfaces.cli.commands.event_queue import BACKGROUND_COMMAND, _bg_pump, _tg_pump
from necli.interfaces.cli.commands.maintenance_tasks import (
    _stop_recap_tasks,
    _stop_round_compress_task,
)
from necli.interfaces.cli.commands.permission_prompt import TerminalPermissionConfirmation
from necli.interfaces.cli.commands.registry import COMMANDS
from necli.interfaces.cli.commands.terminal_runtime import TerminalCallbacks
from necli.interfaces.cli.commands.shell_command import run_shell_command
from necli.interfaces.cli.commands.turn_execution import _run_turn
from necli.interfaces.cli.ui.clipboard import cleanup_old_images
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection


def build_terminal_invocation():
    """Construct interactive adapters over the shared production runtime"""
    composition = create_runtime_composition()
    container = composition.container
    lifecycle = composition.lifecycle
    settings = composition.settings
    provider_bundle = composition.provider_bundle
    providers = provider_bundle.providers
    permissions = composition.permissions
    user_prompts = composition.user_prompts
    make_api_session = composition.make_api_session
    make_helpers = composition.make_helpers
    dependencies = composition.subagent_dependencies
    registry = dependencies["registry"]
    diagnostics = container.runtime.diagnostics
    background = container.runtime.background
    hooks = container.hooks
    cancel_factory = dependencies["cancellation_factory"]
    mentor_sessions = make_mentor_session_factory(**dependencies)

    def poke_tools(*, permission_policy, working_directory):
        """Create an isolated tool executor for a side question"""
        private_registry = registry.copy()
        private_catalog = RegistryToolCatalog(registry=private_registry, settings=settings)
        scope = {"value": None}
        shell = ShellTool(background=background)
        registration = private_registry.get(name="shell")

        if registration is not None:
            private_registry.register(tool=replace(obj=registration, handler=lambda *, call: shell.execute(
                call=call, working_directory=Path(working_directory), cancel_source=scope["value"],
            )))

        executor = RegistryToolExecutor(
            registry=private_registry, catalog=private_catalog, settings=settings,
            permission_policy=permission_policy, event_sink=NullEventSink(), hooks=hooks,
            diagnostics=diagnostics, cancellation_factory=cancel_factory, mode=AgentMode.AGENT,
            handler_context=_handler_directory, bind_cancellation=lambda *, cancellation: scope.update(value=cancellation),
        )
        return private_catalog, executor

    def make_telegram_frontend(*, services, diagnostics):
        """Load and compose Telegram dependencies when the frontend is requested"""
        from necli.bootstrap.telegram_frontend import create_telegram_frontend

        pool = TelegramPoolService(
            repository=SqliteTelegramPool(directory=BASE_DIR / "telegram"),
            instance_id=uuid4().hex[:12], pid=os.getpid(), workdir=os.getcwd(),
        )

        try:
            pool.migrate(
                token=services.settings.get(key="telegram_bot_token", default=""),
                chat_id=services.settings.get(key="telegram_chat_id", default=""),
            )
        except ValueError as error:
            diagnostics.record(level="warning", event_name="telegram.pool.migration_failed", message=str(error), values={})

        return create_telegram_frontend(
            services=services, diagnostics=diagnostics, user_prompts=user_prompts, pool=pool,
        )

    bootstrap = TerminalBootstrap(
        container=container, providers=providers, tools=ToolService(catalog=container.runtime.tool_catalog, settings=settings),
        settings=settings, integrations=lifecycle.integrations,
        make_api_session=make_api_session, model_routes=composition.routes,
        invalidate_model_callback=provider_bundle.registry.invalidate_provider_instances,
        recap_generator=lambda *, conversation_text: make_helpers(session=make_api_session(
            provider_id=settings.get(key="active_api", default=""),
            model_id=settings.get(key="active_api_model", default=""),
        )).recap(conversation_text),
        compression_generator=lambda *, compress_prompt, action: make_helpers(session=make_api_session(
            provider_id=settings.get(key="active_api", default=""),
            model_id=settings.get(key="active_api_model", default=""),
        )).compress_history(compress_prompt=compress_prompt, action=action),
        make_model_helpers=make_helpers, make_poke_tools=poke_tools,
        permissions=permissions, make_telegram_frontend=make_telegram_frontend,
        confirmation=TerminalPermissionConfirmation(permissions=permissions, diagnostics=diagnostics),
        resolve_model=lambda name: model_catalog.resolve_model(name=name),
        list_models=model_catalog.list_models,
    )
    console = Console()

    def prepare_terminal(*, state, shell):
        """Bind terminal actions and optional mentor execution"""
        state.mentor_session_factory = mentor_sessions
        state.mentor_control_factory = lambda: SubagentControl(cancellation_factory=cancel_factory)
        bind_terminal_actions(
            state=state, shell=shell, user_prompts=user_prompts,
            report_directory=BASE_DIR / "insights",
        )

    async def shell_command(*, state, command):
        """Execute a user shell command with the workspace environment"""
        with use_cli_projection(projection=state.projection):
            await run_shell_command(
                command=command, cwd=state.workdir,
                env=shell_environment(working_dir=state.workdir),
                processes=background, shell=state.shell,
            )

    callbacks = TerminalCallbacks(
        cleanup_images=partial(cleanup_old_images, directory=BASE_DIR / "clipboard_images"),
        turn=_run_turn, slash=partial(_run_slash, console=console),
        immediate_slash=partial(_run_immediate_slash, console=console),
        telegram_pump=_tg_pump, background_pump=_bg_pump,
        refresh_status=_refresh_status, activity=_set_activity_status,
        replay=_ctrl_o_replay, mirror_user=_mirror_user_to_tg,
        task_done=_log_task_error, stop_recap=_stop_recap_tasks,
        stop_compression=_stop_round_compress_task,
        refresh_appearance=settings.refresh_appearance, prepare=prepare_terminal,
        shell_command=shell_command,
    )
    shell_factory = bind_terminal_shell(
        settings=settings, display=DisplaySettingsAdapter(settings=settings),
        slash_commands=tuple((cmd.name, cmd.desc_key) for cmd in COMMANDS),
        history_path=BASE_DIR / "history", log_debug=logger.debug,
        log_warning=logger.warning, atomic_write=atomic_write_text, diagnostics=diagnostics,
    )
    updates = RepositoryUpdateService(
        repo_dir=Path(__file__).resolve().parents[2], state_file=BASE_DIR / "update_check.json",
        settings=settings, diagnostics=diagnostics,
    )
    return bind_interactive_invocation(
        bootstrap=bootstrap, lifecycle=lifecycle, console=console,
        callbacks=callbacks, make_shell=shell_factory, background_command=BACKGROUND_COMMAND,
        updates=updates,
    )
