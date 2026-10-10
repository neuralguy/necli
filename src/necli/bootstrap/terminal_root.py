from __future__ import annotations

import base64
import mimetypes
from dataclasses import replace
from functools import partial
from pathlib import Path

from rich.console import Console

import necli.infrastructure.providers.model_catalog as model_catalog
from necli.application.agent.commit_agent import run_commit_agent
from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.subagents.control import SubagentControl
from necli.application.model_access import ApplicationModelAccess
from necli.application.model_invocation import (
    ApplicationModelConversation,
    ApplicationModelGateway,
    ModelInvocationService,
)
from necli.application.prompts.builder import PromptBuilder
from necli.application.tools.model_schemas import model_tool_schemas
from necli.application.tools.service import ToolService
from necli.bootstrap.container import ApplicationContainer
from necli.bootstrap.context_pruning import make_prune_options
from necli.bootstrap.interactive_bootstrap import TerminalBootstrap
from necli.bootstrap.lifecycle import ApplicationLifecycle
from necli.bootstrap.memory import create_memory_repository
from necli.bootstrap.mentor import make_mentor_session_factory
from necli.bootstrap.model_invocation import build_api_session, create_model_helpers
from necli.bootstrap.model_routes import create_model_route_resolver
from necli.bootstrap.observability import create_diagnostics, create_telemetry
from necli.bootstrap.prompts import create_prompt_context_assembler
from necli.bootstrap.providers import create_provider_services
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory, _handler_directory
from necli.bootstrap.session import create_session_service
from necli.bootstrap.subagents import make_subagent_handler_factory
from necli.bootstrap.terminal_actions import bind_terminal_actions
from necli.bootstrap.terminal_launcher import bind_interactive_invocation
from necli.bootstrap.terminal_shell import bind_terminal_shell
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.models.prompts import PromptTemplates
from necli.core.ports.events import NullEventSink
from necli.infrastructure.configuration.frontend import (
    DisplaySettingsAdapter,
    PermissionSettingsAdapter,
)
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import (
    APIS_FILE,
    BASE_DIR,
    SESSIONS_DIR,
    UI_FILE,
    USER_PROMPT_FILE,
    USER_PROMPTS_DIR,
    resource_path,
)
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
from necli.infrastructure.hooks.runtime import RuntimeHooks
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.infrastructure.persistence.user_prompts import FileUserPromptRepository
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.providers.pricing import FrontendModelStatistics
from necli.infrastructure.session.notes import FileSessionNotesRepository
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.result_cache import ResultCache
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
from necli.interfaces.cli.commands.turn_execution import _run_turn
from necli.interfaces.cli.ui.clipboard import cleanup_old_images
from necli.interfaces.headless.bootstrap import HeadlessRunDependencies
from necli.interfaces.headless.command import HeadlessInvocation
from necli.resources.prompts import native
from necli.resources.prompts.commit_agent import (
    COMMIT_AGENT_SYSTEM_EXTENSION,
    build_commit_task_prompt,
)


def _read_images(*, image_paths: list) -> list[dict]:
    """Read user-approved image paths as provider-compatible data URLs."""
    result = []
    for image_path in image_paths:
        path = Path(image_path)
        mime = mimetypes.guess_type(path.name)[0]
        if mime not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
            raise ValueError(f"Unsupported image: {path}")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        result.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
    return result


def build_terminal_invocation():
    """Construct the interactive terminal invocation without process-global state."""
    return _build_invocation(headless=False)


def build_headless_invocation() -> HeadlessInvocation:
    """Construct a headless run with the same production adapters as the CLI."""
    return _build_invocation(headless=True)


def _build_invocation(*, headless: bool):
    """Assemble a new run; select the frontend boundary only after construction."""
    settings = UiSettingsAdapter(general=SettingsAdapter(), file=UI_FILE)
    registry = create_builtin_tool_registry()
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    lifecycle = ApplicationLifecycle(registry=registry)
    diagnostics = create_diagnostics()
    telemetry = create_telemetry()
    events = NullEventSink()
    background = BackgroundSupervisor(event_sink=events)

    def cancel_factory():
        """Create cancellation scoped to this invocation's background supervisor"""
        return CancellationScope(processes=background)

    hooks = RuntimeHooks()
    permissions = PermissionSettingsAdapter()
    provider_bundle = create_provider_services(
        configuration=ApiConfiguration(file=APIS_FILE),
        settings=settings,
        definitions_directory=resource_path("apis", "definitions"),
    )
    providers = provider_bundle.providers
    gateway = ProviderModelGateway(
        provider_factory=provider_bundle.registry.get_provider, settings=settings
    )
    token_counter = LocalTokenCounter()
    sessions = create_session_service(
        root=SESSIONS_DIR,
        pricing=FrontendModelStatistics(providers=providers, settings=settings),
        token_counter=token_counter,
    )
    memory = create_memory_repository()
    skills = FilesystemSkillRepository()
    user_prompts = FileUserPromptRepository(
        directory=USER_PROMPTS_DIR, legacy_path=USER_PROMPT_FILE, settings=settings
    )
    prompt_builder = PromptBuilder(
        templates=PromptTemplates(
            role=native.ROLE,
            role_enforcement=native.ROLE_ENFORCEMENT,
            base=native.BASE,
            mode_planning=native.MODE_PLANNING,
            mode_swarm=native.MODE_SWARM,
            subagents_guide=native.SUBAGENTS_GUIDE,
        )
    )
    assembler_factory = partial(
        create_prompt_context_assembler,
        settings=settings,
        user_prompts=user_prompts,
        skills=skills,
        memory=memory,
        integrations=lifecycle.integrations,
        tool_catalog=catalog,
    )
    routes = create_model_route_resolver(settings=settings, providers=providers)

    def make_api_session(*, provider_id: str, model_id: str):
        return build_api_session(
            provider_id=provider_id, model_id=model_id, gateway=gateway, read_images=_read_images
        )

    def make_helpers(*, session):
        return create_model_helpers(
            session=session, routes=routes, diagnostics=diagnostics, read_images=_read_images
        )

    def make_invoker(*, session, cache=None):
        return ModelInvocationService(
            session=session,
            diagnostics=diagnostics,
            cache=cache if cache is not None else ResultCache(),
            read_images=_read_images,
            sanitize=sanitize_response,
            prune_options=make_prune_options(settings=settings, session=session),
        )

    def make_conversation(*, session, event_sink, cache):
        return ApplicationModelConversation(
            session=session,
            invoker=make_invoker(session=session, cache=cache),
            schema_provider=model_tool_schemas,
        )

    baseline_executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=None,
        event_sink=events,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=cancel_factory,
        mode=AgentMode.AGENT,
        handler_context=_handler_directory,
        bind_cancellation=lambda *, cancellation: None,
    )
    runtime = AgentRuntime(
        model_gateway=ApplicationModelGateway(
            gateway=gateway, invoker_factory=make_invoker, schema_provider=model_tool_schemas
        ),
        background=background,
        event_sink=events,
        tool_catalog=catalog,
        tool_executor=baseline_executor,
        diagnostics=diagnostics,
        telemetry=telemetry,
    )
    subagent_handlers = make_subagent_handler_factory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=cancel_factory,
        memory_repository=memory,
        background_process_control=background,
        model_gateway=gateway,
        model_routes=routes,
        providers=providers,
        prompt_assembler_factory=assembler_factory,
        prompt_builder=prompt_builder,
        scratch_root=BASE_DIR / "subagents",
    )
    mentor_sessions = make_mentor_session_factory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=cancel_factory,
        memory_repository=memory,
        background_process_control=background,
        model_gateway=gateway,
        prompt_assembler_factory=assembler_factory,
        prompt_builder=prompt_builder,
        scratch_root=BASE_DIR / "subagents",
    )
    tools = RegistryRunToolServicesFactory(
        registry=registry,
        settings=settings,
        hooks=hooks,
        diagnostics=diagnostics,
        cancellation_factory=cancel_factory,
        memory_repository=memory,
        background_process_control=background,
        subagent_handler_factory=subagent_handlers,
    )
    container = ApplicationContainer(
        runtime=runtime,
        session_service=sessions,
        skill_repository=skills,
        prompt_builder=prompt_builder,
        prompt_assembler_factory=assembler_factory,
        run_tools=tools,
        conversation_factory=make_conversation,
        hooks=hooks,
        token_counter=token_counter,
        session_notes=FileSessionNotesRepository(),
        file_state=WorkspaceFileStateReader(),
    )
    if headless:
        lifecycle.initialize_data()
        return HeadlessInvocation(
            services=HeadlessRunDependencies(
                providers=providers,
                settings=settings,
                create_agent_run=container.create_agent_run,
            ),
            selection=ModelSelection(
                provider_id=settings.get(key="active_api", default=""),
                model_id=settings.get(key="active_api_model", default=""),
            ),
            permissions=permissions,
        )

    class CommitToolCatalog:
        """Expose only the shell descriptor to the background commit model."""

        def descriptors(self, *, mode):
            return tuple(d for d in catalog.descriptors(mode=mode) if d.name == "shell")

        def get(self, *, name):
            return catalog.get(name=name) if name == "shell" else None

        def all_descriptors(self):
            return self.descriptors(mode=AgentMode.AGENT)

    commit_catalog = CommitToolCatalog()
    commit_access = ApplicationModelAccess(schema_provider=lambda *, mode: [], gateway=gateway)

    def make_commit_agent(*, state):
        async def commit(*, hint="", on_status=None):
            provider_id = str(settings.get(key="active_api", default="") or "")
            model_id = str(settings.get(key="active_api_model", default="") or "")
            if not provider_id or not model_id:
                raise RuntimeError("Select an API model before using /commit")
            # A fresh terminal run has only a placeholder executor in its
            # AgentContext until the first normal turn. Never pass that
            # placeholder to /commit: it has no permission policy or turn-local
            # shell handler, and fails on the very first Git command.
            commit_context = replace(
                state.agent_run.context,
                mode=AgentMode.AGENT.value,
                permission_policy=state.permission_policy,
                event_handler=NullEventSink(),
                tool_cancel_scope=None,
                background_tasks=set(),
            )
            commit_tools = state.agent_run.run_tools(
                context=commit_context,
                model=state.agent_run.model,
                interaction=None,
                background=False,
            )
            return await run_commit_agent(
                provider_id=provider_id,
                model_id=model_id,
                working_dir=state.workdir,
                model_access=commit_access,
                prompt_assembler=assembler_factory(
                    model=ModelSelection(provider_id=provider_id, model_id=model_id)
                ),
                prompt_builder=prompt_builder,
                system_extension=lambda: COMMIT_AGENT_SYSTEM_EXTENSION,
                build_task_prompt=build_commit_task_prompt,
                catalog=commit_catalog,
                executor=commit_tools.executor,
                hint=hint,
                on_status=on_status,
            )

        return commit

    def make_telegram_frontend(*, services, diagnostics):
        """Load and compose Telegram dependencies when the frontend is requested"""
        from necli.bootstrap.telegram_frontend import create_telegram_frontend

        return create_telegram_frontend(
            services=services,
            diagnostics=diagnostics,
            user_prompts=user_prompts,
        )

    bootstrap = TerminalBootstrap(
        container=container,
        providers=providers,
        tools=ToolService(catalog=catalog, settings=settings),
        settings=settings,
        integrations=lifecycle.integrations,
        make_api_session=make_api_session,
        model_routes=routes,
        invalidate_model_callback=provider_bundle.registry.invalidate_provider_instances,
        recap_generator=lambda *, conversation_text: make_helpers(
            session=make_api_session(
                provider_id=settings.get(key="active_api", default=""),
                model_id=settings.get(key="active_api_model", default=""),
            )
        ).recap(conversation_text),
        compression_generator=lambda *, history_text, action: make_helpers(
            session=make_api_session(
                provider_id=settings.get(key="active_api", default=""),
                model_id=settings.get(key="active_api_model", default=""),
            )
        ).compress_history(history_text, action),
        make_model_helpers=make_helpers,
        commit_agent_factory=make_commit_agent,
        memory_repository=memory,
        permissions=permissions,
        make_telegram_frontend=make_telegram_frontend,
        confirmation=TerminalPermissionConfirmation(
            permissions=permissions, diagnostics=diagnostics
        ),
        resolve_model=lambda name: model_catalog.resolve_model(name=name),
        list_models=model_catalog.list_models,
    )
    console = Console()

    def prepare_terminal(*, state, shell):
        state.mentor_session_factory = mentor_sessions
        state.mentor_control_factory = lambda: SubagentControl(cancellation_factory=cancel_factory)
        bind_terminal_actions(
            state=state,
            shell=shell,
            user_prompts=user_prompts,
            report_directory=BASE_DIR / "insights",
        )

    callbacks = TerminalCallbacks(
        cleanup_images=partial(cleanup_old_images, directory=BASE_DIR / "clipboard_images"),
        turn=_run_turn,
        slash=partial(_run_slash, console=console),
        immediate_slash=partial(_run_immediate_slash, console=console),
        telegram_pump=_tg_pump,
        background_pump=_bg_pump,
        refresh_status=_refresh_status,
        activity=_set_activity_status,
        replay=_ctrl_o_replay,
        mirror_user=_mirror_user_to_tg,
        task_done=_log_task_error,
        stop_recap=_stop_recap_tasks,
        stop_compression=_stop_round_compress_task,
        prepare=prepare_terminal,
    )
    shell_factory = bind_terminal_shell(
        settings=settings,
        display=DisplaySettingsAdapter(),
        slash_commands=tuple((cmd.name, cmd.desc_key) for cmd in COMMANDS),
        history_path=BASE_DIR / "history",
        log_debug=logger.debug,
        log_warning=logger.warning,
        atomic_write=atomic_write_text,
        diagnostics=diagnostics,
    )
    updates = RepositoryUpdateService(
        repo_dir=Path(__file__).resolve().parents[2],
        state_file=BASE_DIR / "update_check.json",
        settings=settings,
        diagnostics=diagnostics,
    )
    return bind_interactive_invocation(
        bootstrap=bootstrap,
        lifecycle=lifecycle,
        console=console,
        callbacks=callbacks,
        make_shell=shell_factory,
        background_command=BACKGROUND_COMMAND,
        updates=updates,
    )
