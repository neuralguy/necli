from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.sanitizer import sanitize_response
from necli.application.model_invocation import (
    ApplicationModelConversation,
    ApplicationModelGateway,
    ModelInvocationService,
)
from necli.application.model_routes import ModelRouteResolver
from necli.application.prompts.builder import PromptBuilder
from necli.application.tools.model_schemas import model_tool_schemas
from necli.bootstrap.container import ApplicationContainer
from necli.bootstrap.context_pruning import make_prune_options
from necli.bootstrap.lifecycle import ApplicationLifecycle
from necli.bootstrap.model_invocation import build_api_session, create_model_helpers
from necli.bootstrap.model_routes import create_model_route_resolver
from necli.bootstrap.observability import create_diagnostics, create_telemetry
from necli.bootstrap.prompts import create_prompt_context_assembler
from necli.bootstrap.providers import ProviderServices, create_provider_services
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory, _handler_directory
from necli.bootstrap.session import create_session_service
from necli.bootstrap.subagents import make_subagent_handler_factory
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.models.prompts import PromptTemplates
from necli.core.ports.events import NullEventSink
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.configuration.paths import (
    APIS_FILE,
    BASE_DIR,
    SESSIONS_DIR,
    USER_PROMPT_FILE,
    USER_PROMPTS_DIR,
    resource_path,
)
from necli.infrastructure.configuration.permissions import PermissionSettingsAdapter
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.filesystem.images import read_images
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
from necli.infrastructure.hooks.runtime import RuntimeHooks
from necli.infrastructure.persistence.user_prompts import FileUserPromptRepository
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.providers.pricing import FrontendModelStatistics
from necli.infrastructure.providers.subq import SubQDecisionService
from necli.infrastructure.session.notes import FileSessionNotesRepository
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.headless.bootstrap import HeadlessRunDependencies
from necli.interfaces.headless.command import HeadlessInvocation
from necli.interfaces.headless.server import ServeInvocation, serve
from necli.resources.prompts import base


@dataclass(slots=True, kw_only=True)
class RuntimeComposition:
    """Carry shared production composition to the selected frontend"""

    container: ApplicationContainer
    lifecycle: ApplicationLifecycle
    settings: SettingsPort
    provider_bundle: ProviderServices
    permissions: PermissionSettingsAdapter
    user_prompts: FileUserPromptRepository
    routes: ModelRouteResolver
    make_api_session: Callable
    make_helpers: Callable
    subagent_dependencies: dict


def create_runtime_composition(*, settings: SettingsPort) -> RuntimeComposition:
    """Assemble shared adapters using the selected frontend's settings"""
    registry = create_builtin_tool_registry()
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    lifecycle = ApplicationLifecycle(registry=registry)
    diagnostics = create_diagnostics()
    telemetry = create_telemetry()
    events = NullEventSink()
    background = BackgroundSupervisor(event_sink=events)

    def cancel_factory():
        """Create process cancellation scoped to this runtime supervisor"""
        return CancellationScope(processes=background)

    hooks = RuntimeHooks()
    permissions = PermissionSettingsAdapter()
    provider_bundle = create_provider_services(
        configuration=ApiConfiguration(file=APIS_FILE), settings=settings,
        definitions_directory=resource_path("apis", "definitions"),
    )
    providers = provider_bundle.providers
    gateway = ProviderModelGateway(provider_factory=provider_bundle.registry.get_provider, settings=settings)
    token_counter = LocalTokenCounter()
    sessions = create_session_service(root=SESSIONS_DIR, pricing=FrontendModelStatistics(providers=providers, settings=settings), token_counter=token_counter)
    skills = FilesystemSkillRepository()
    user_prompts = FileUserPromptRepository(directory=USER_PROMPTS_DIR, legacy_path=USER_PROMPT_FILE, settings=settings)
    prompt_builder = PromptBuilder(templates=PromptTemplates(
        role=base.ROLE, role_enforcement=base.ROLE_ENFORCEMENT,
        base=base.BASE, mode_planning=base.MODE_PLANNING,
        subagents_agent=base.SUBAGENTS_AGENT, subagents_swarm=base.SUBAGENTS_SWARM,
    ))
    assembler_factory = partial(
        create_prompt_context_assembler, settings=settings, user_prompts=user_prompts,
        skills=skills,
    )
    routes = create_model_route_resolver(settings=settings, providers=providers)

    def make_api_session(*, provider_id: str, model_id: str):
        """Open neutral conversation state with the shared transport"""
        return build_api_session(provider_id=provider_id, model_id=model_id, gateway=gateway, read_images=read_images)

    def make_helpers(*, session):
        """Bind routed helper requests to one conversation"""
        return create_model_helpers(session=session, routes=routes, diagnostics=diagnostics, read_images=read_images)

    def make_invoker(*, session, cache=None):
        """Connect image descriptions only when an image route is configured"""
        describe_images = None

        if routes.configured_route(kind="image") is not None:
            describe_images = make_helpers(session=session).describe_images

        owns_cache = cache is None

        if owns_cache:
            cache = ResultCache()

        return ModelInvocationService(
            session=session, diagnostics=diagnostics, cache=cache,
            read_images=read_images, sanitize=sanitize_response,
            prune_options=make_prune_options(settings=settings, session=session),
            describe_images=describe_images, image_mode=routes.image_mode(), owns_cache=owns_cache,
        )

    def make_conversation(*, session, event_sink, cache):
        """Bind application invocation to existing neutral history"""
        return ApplicationModelConversation(session=session, invoker=make_invoker(session=session, cache=cache), schema_provider=model_tool_schemas)

    baseline_executor = RegistryToolExecutor(
        registry=registry, catalog=catalog, permission_policy=None,
        event_sink=events, hooks=hooks, diagnostics=diagnostics,
        cancellation_factory=cancel_factory, mode=AgentMode.AGENT,
        handler_context=_handler_directory, bind_cancellation=lambda *, cancellation: None,
    )
    runtime = AgentRuntime(
        model_gateway=ApplicationModelGateway(gateway=gateway, invoker_factory=make_invoker, schema_provider=model_tool_schemas),
        background=background, event_sink=events, tool_catalog=catalog, tool_executor=baseline_executor,
        diagnostics=diagnostics, telemetry=telemetry, decisions=SubQDecisionService(settings=settings),
    )
    subagent_dependencies = dict(
        registry=registry, settings=settings, hooks=hooks, diagnostics=diagnostics,
        cancellation_factory=cancel_factory, background_process_control=background, model_gateway=gateway,
        prompt_assembler_factory=assembler_factory, prompt_builder=prompt_builder,
        scratch_root=BASE_DIR / "subagents",
    )
    subagent_handlers = make_subagent_handler_factory(
        **subagent_dependencies, model_routes=routes, providers=providers, workflow_root=BASE_DIR / "workflow",
    )
    tools = RegistryRunToolServicesFactory(
        registry=registry, settings=settings, hooks=hooks, diagnostics=diagnostics,
        cancellation_factory=cancel_factory, session_repository=sessions.repository,
        background_process_control=background, subagent_handler_factory=subagent_handlers,
    )
    container = ApplicationContainer(
        runtime=runtime, session_service=sessions, skill_repository=skills,
        prompt_builder=prompt_builder, prompt_assembler_factory=assembler_factory,
        run_tools=tools, conversation_factory=make_conversation, hooks=hooks,
        token_counter=token_counter, session_notes=FileSessionNotesRepository(),
        file_state=WorkspaceFileStateReader(),
    )
    return RuntimeComposition(
        container=container, lifecycle=lifecycle, settings=settings,
        provider_bundle=provider_bundle, permissions=permissions, user_prompts=user_prompts,
        routes=routes, make_api_session=make_api_session, make_helpers=make_helpers,
        subagent_dependencies=subagent_dependencies,
    )


def build_headless_invocation() -> HeadlessInvocation:
    """Construct a headless run with production adapters and no terminal frontend"""
    settings_overrides: dict[str, object] = {}
    composition = create_runtime_composition(settings=SettingsAdapter.for_invocation(overrides=settings_overrides))
    lifecycle = composition.lifecycle
    lifecycle.initialize_data()

    @asynccontextmanager
    async def open_runtime():
        """Keep integrations and shared runtime resources alive for one headless invocation"""
        try:
            lifecycle.attach_runtime(runtime=composition.container.runtime)
            await lifecycle.start(monitor_stalls=False)
            yield
        finally:
            await lifecycle.close()

    return HeadlessInvocation(
        services=HeadlessRunDependencies(
            providers=composition.provider_bundle.providers, settings=composition.settings,
            settings_overrides=settings_overrides, create_agent_run=composition.container.create_agent_run,
        ),
        selection=ModelSelection(
            provider_id=composition.settings.get(key="active_api", default=""),
            model_id=composition.settings.get(key="active_api_model", default=""),
        ),
        permissions=composition.permissions,
        open_runtime=open_runtime,
    )


def build_serve_invocation() -> ServeInvocation:
    """Compose a listener with a fresh headless runtime for each request"""
    return ServeInvocation(start=partial(serve, create_invocation=build_headless_invocation))
