from collections.abc import Callable
from pathlib import Path

from necli.application.agent.dependencies import RunToolServicesFactory
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.runner import AgentRun
from necli.application.agent.runtime import AgentRuntime
from necli.application.conversation import ApiSession
from necli.application.frontend.dependencies import (
    FrontendServices,
    ModeChangedCallback,
    ModelChangedCallback,
)
from necli.application.integrations.service import IntegrationService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.providers.service import ProviderService
from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.application.sessions.service import SessionService
from necli.application.sessions.session import Session
from necli.application.tools.service import ToolService
from necli.bootstrap.frontend import create_frontend_runtime
from necli.bootstrap.planning import create_plan_service
from necli.bootstrap.presets import create_preset_service
from necli.bootstrap.skills import create_skill_service
from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.ports.events import CompositeEventSink, EventSink
from necli.core.ports.frontend_settings import PermissionSettings
from necli.core.ports.hooks import HookPort
from necli.core.ports.interaction import UserInteractionPort
from necli.core.ports.model import ModelConversation
from necli.core.ports.permission import PermissionPolicy
from necli.core.ports.session_notes import SessionNotesRepository
from necli.core.ports.settings import SettingsPort
from necli.core.ports.skills import SkillRepository
from necli.core.ports.tokens import TokenCounter
from necli.core.ports.workspace import FileStateReader
from necli.infrastructure.configuration.frontend import PinnedSessionsAdapter
from necli.infrastructure.git import GitRepository as GitRepositoryAdapter
from necli.infrastructure.observability.event_telemetry import TypedEventTelemetry
from necli.infrastructure.providers.pricing import FrontendModelStatistics
from necli.infrastructure.tools.runtime.result_cache import ResultCache


class ApplicationContainer:
    """Own shared runtime infrastructure and create fully composed agent runs"""

    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        session_service: SessionService,
        skill_repository: SkillRepository,
        prompt_builder: PromptBuilder,
        prompt_assembler_factory: Callable[..., PromptContextAssembler],
        run_tools: RunToolServicesFactory,
        conversation_factory: Callable[..., ModelConversation],
        hooks: HookPort,
        token_counter: TokenCounter,
        session_notes: SessionNotesRepository,
        file_state: FileStateReader,
    ) -> None:
        """Store required application collaborators"""
        self.runtime = runtime
        self.session_service = session_service
        self.skill_repository = skill_repository
        self.prompt_builder = prompt_builder
        self.prompt_assembler_factory = prompt_assembler_factory
        self.run_tools = run_tools
        self.conversation_factory = conversation_factory
        self.hooks = hooks
        self.token_counter = token_counter
        self.session_notes = session_notes
        self.file_state = file_state

    def create_agent_run(
        self,
        *,
        provider_id: str,
        model_id: str,
        display_name: str,
        working_directory: str,
        mode: str = "agent",
        session: Session | None = None,
        api_session: ApiSession | None = None,
        event_sink: EventSink | None = None,
        permission_policy: PermissionPolicy | None = None,
        subagent_max_concurrency: int = 12,
        interaction_port: UserInteractionPort | None = None,
        delivery=None,
        continuation=None,
        working_round: Callable | None = None,
        background: bool = False,
    ) -> AgentRun:
        """Create a run with fresh per-run services"""
        sink = self.runtime.event_sink

        if event_sink is not None:
            sink = event_sink

        recorder = TypedEventRecorder()
        telemetry_projection = TypedEventTelemetry(sink=self.runtime.telemetry.sink)
        sink = CompositeEventSink(sinks=(sink, recorder, telemetry_projection))
        selection = ModelSelection(
            provider_id=provider_id, model_id=model_id, display_name=display_name
        )
        conversation = None
        result_cache = ResultCache()

        if api_session is not None:
            conversation = self.conversation_factory(
                session=api_session, event_sink=sink, cache=result_cache
            )

        directory = Path(working_directory)
        plan_directory = directory

        if session is not None:
            plan_directory = self.session_service.location(session=session, create=True)

        assembler = self.prompt_assembler_factory(model=selection)
        active_delivery = delivery

        if active_delivery is None:
            active_delivery = CallbackDelivery()

        active_continuation = continuation

        if active_continuation is None:
            active_continuation = unrecorded_continuation

        return AgentRun(
            runtime=self.runtime,
            model=selection,
            working_directory=directory,
            mode=AgentMode(value=mode),
            session=session,
            conversation=conversation,
            event_sink=sink,
            permission_policy=permission_policy,
            subagent_max_concurrency=subagent_max_concurrency,
            interaction_port=interaction_port,
            delivery=active_delivery,
            continuation=active_continuation,
            working_round=working_round,
            background=background,
            hooks=self.hooks,
            result_cache=result_cache,
            token_counter=self.token_counter,
            session_notes=self.session_notes,
            file_state=self.file_state,
            prompt_assembler=assembler,
            prompt_builder=self.prompt_builder,
            run_tools=self.run_tools,
            plan_service=create_plan_service(directory=plan_directory),
            session_service=self.session_service,
            skills=create_skill_service(
                repository=self.skill_repository, diagnostics=self.runtime.diagnostics
            ),
        )

    def frontend_services(
        self,
        *,
        agent_run: AgentRun,
        providers: ProviderService,
        tools: ToolService,
        integrations: IntegrationService,
        settings: SettingsPort,
        permissions: PermissionSettings | None = None,
        invalidate_model_callback: Callable[[], None],
        on_model_changed: ModelChangedCallback | None = None,
        on_mode_changed: ModeChangedCallback | None = None,
    ) -> FrontendServices:
        """Expose one explicitly bound frontend bundle from the owned composition root."""
        frontend_runtime, frontend_sessions = create_frontend_runtime(
            agent_run=agent_run,
            session_service=self.session_service,
            invalidate_model_callback=invalidate_model_callback,
            on_model_changed=on_model_changed,
            on_mode_changed=on_mode_changed,
        )
        return FrontendServices(
            providers=providers,
            model_stats=FrontendModelStatistics(providers=providers, settings=settings),
            diagnostics=self.runtime.diagnostics,
            git=GitRepositoryAdapter(),
            tools=tools,
            sessions=frontend_sessions,
            runtime=frontend_runtime,
            integrations=integrations,
            settings=settings,
            background=self.runtime.background,
            create_agent_run=self.create_agent_run,
            pinned=PinnedSessionsAdapter(),
            permissions=permissions,
            presets=create_preset_service(),
        )
