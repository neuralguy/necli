from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

from necli.application.agent import lifecycle_operations
from necli.application.agent.context import AgentContext
from necli.application.agent.dependencies import RunToolServicesFactory
from necli.application.agent.engine import AgentEngine, AgentEngineServices
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.loop_kernel import ModelToolLoop
from necli.application.agent.main_lifecycle import MainLifecycle
from necli.application.agent.main_policies import ContinuationFactory, ModelDelivery
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.turn import AgentTurn, use_agent_turn
from necli.application.conversation import ApiSession
from necli.application.planning.service import PlanService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.application.sessions.service import SessionService
from necli.application.sessions.session import Session
from necli.application.skills.service import SkillService
from necli.core.models.agent import AgentMode, ModelSelection, TurnResult, TurnState
from necli.core.models.agent_events import TurnCompleted
from necli.core.models.archive import ArchiveReference
from necli.core.models.events import AgentEvent, BackgroundJobEvent
from necli.core.ports.events import EventSink
from necli.core.ports.hooks import HookPort
from necli.core.ports.interaction import FileDeliveryPort, UserInteractionPort
from necli.core.ports.model import ModelConversation
from necli.core.ports.permission import PermissionPolicy
from necli.core.ports.result_cache import ResultCachePort
from necli.core.ports.session_notes import SessionNotesRepository
from necli.core.ports.tokens import TokenCounter
from necli.core.ports.workspace import FileStateReader


class _RecordedRunEvents:
    """Record run events and deliver them to the frontend"""

    def __init__(self, *, recorder: TypedEventRecorder, frontend: EventSink) -> None:
        """Bind recording and presentation to the same run"""
        self.recorder = recorder
        self.frontend = frontend

    def emit(self, *, event: AgentEvent) -> None:
        """Finalize background presentation even when recording fails"""
        if isinstance(event, BackgroundJobEvent) and event.kind == "updated" and event.job.status != "running":
            try:
                self.recorder.emit(event=event)
            finally:
                self.frontend.emit(event=event)

            return

        self.recorder.emit(event=event)
        self.frontend.emit(event=event)


class AgentRun:
    """Owns conversation, context, serialization and cleanup for one run"""

    def __init__(
        self,
        runtime: AgentRuntime,
        model: ModelSelection,
        working_directory: Path,
        mode: AgentMode = AgentMode.AGENT,
        *,
        session: Session | None = None,
        conversation: ModelConversation | None = None,
        event_sink: EventSink | None = None,
        permission_policy: PermissionPolicy | None = None,
        subagent_max_concurrency: int = 30,
        interaction_port: UserInteractionPort | None = None,
        engine: AgentEngine | None = None,
        delivery: ModelDelivery,
        continuation: ContinuationFactory,
        working_round: Callable | None = None,
        background: bool = False,
        hooks: HookPort,
        result_cache: ResultCachePort,
        token_counter: TokenCounter,
        session_notes: SessionNotesRepository,
        file_state: FileStateReader,
        prompt_assembler: PromptContextAssembler,
        prompt_builder: PromptBuilder,
        run_tools: RunToolServicesFactory,
        plan_service: PlanService | None = None,
        session_service: SessionService | None = None,
        skills: SkillService | None = None,
    ) -> None:
        """Initialize the run state and its provider conversation"""
        self.runtime = runtime
        self.session = session
        self.session_service = session_service
        self.model = model
        self.working_directory = working_directory
        self.mode = mode

        if conversation is None:
            conversation = runtime.model_gateway.open(selection=model)

        self.conversation = conversation

        if isinstance(conversation.session, ApiSession):
            conversation.session.selection = model

        if event_sink is None:
            event_sink = runtime.event_sink

        self._recorder = TypedEventRecorder()

        if session_service is not None:
            self._recorder = TypedEventRecorder(session=session, save_session=session_service.save, append_event=session_service.append_event)

            if session is not None:
                session_service.track(session=session)

        self.event_sink = event_sink

        if session_service is not None:
            self.event_sink = _RecordedRunEvents(recorder=self._recorder, frontend=event_sink)

        runtime.background.bind_event_sink(event_sink=self.event_sink)
        self.run_tools = run_tools
        self.interaction_port = interaction_port
        self.engine = engine
        self.delivery = delivery
        self.continuation = continuation
        self.working_round = working_round
        self.background = background
        self.hooks = hooks

        self.context = AgentContext(
            working_dir=str(working_directory),
            plan_service=plan_service,
            session_id=getattr(session, "id", ""),
            mode=mode.value,
            event_handler=self.event_sink,
            permission_policy=permission_policy,
            subagent_max_concurrency=subagent_max_concurrency,
            api_session=self.conversation.session,
            conversation=self.conversation,
            result_cache=result_cache,
            token_counter=token_counter,
            session_notes=session_notes,
            file_state=file_state,
            prompt_assembler=prompt_assembler,
            prompt_builder=prompt_builder,
            diagnostics=runtime.diagnostics,
            tool_catalog=runtime.tool_catalog,
            tool_executor=runtime.tool_executor,
            background_manager=runtime.background,
            skills=skills,
        )

        if session is not None and session_service is not None:
            self.context.subagent_activity.bind_session(session=session)
            self.context.save_subagent_run = self.save_subagent_run

        self.turn_lock = asyncio.Lock()
        self._closed = False

        if self.engine is None:
            self.engine = AgentEngine(loop=ModelToolLoop(), services=self._resolve_services)

    def _resolve_services(self, *, request: AgentRunRequest) -> AgentEngineServices:
        """Create fresh lifecycle services bound to the current run state"""
        return MainLifecycle(
            context=self.context,
            conversation=self.conversation,
            model=self.model.display_name or self.model.model_id,
            session=self.session,
            session_service=self.session_service,
            delivery=self.delivery,
            continuation=self.continuation,
            working_round=self.working_round,
            prompt_hooks=lifecycle_operations.run_user_prompt_hooks,
            execute_batch=execute_and_show_async,
            hooks=self.hooks,
            background=self.runtime.background,
        )

    async def execute(self, *, request: AgentRunRequest) -> TurnResult:
        """Execute every typed request through the same run-owned engine"""
        engine_result: TurnResult | None = None

        async def operation() -> str:
            """Execute one serialized turn through the composed engine"""
            nonlocal engine_result
            engine_result = await self.engine.execute(request=request)
            return engine_result.text

        result = await self._execute_turn(
            operation=operation, background=self.background, event_sink=request.event_sink,
            user_initiated=request.user_initiated and not request.background_resume, file_delivery=request.file_delivery,
        )

        if engine_result is not None:
            return replace(result, usage=engine_result.usage, tool_results=engine_result.tool_results)

        return result

    async def _execute_turn(self, operation: Callable[[], Awaitable[str]], *, background: bool, event_sink: EventSink | None = None, user_initiated: bool = True, file_delivery: FileDeliveryPort | None = None) -> TurnResult:
        """Serialize and execute an operation as one agent turn"""
        if self._closed:
            raise RuntimeError("agent run is closed")

        async with self.turn_lock:
            if self._closed:
                raise RuntimeError("agent run is closed")

            if event_sink is not None:
                self.event_sink = event_sink

                if self.session_service is not None:
                    self.event_sink = _RecordedRunEvents(recorder=self._recorder, frontend=event_sink)

                self.context.event_handler = self.event_sink
                self.runtime.background.bind_event_sink(event_sink=self.event_sink)

            if user_initiated:
                self.context.routing_state = {}

            turn = AgentTurn(
                operation=operation,
                is_interrupted=lambda: self.context.interrupted,
                routing_state=self.context.routing_state,
            )
            services = self.run_tools(
                context=self.context, model=self.model, interaction=self.interaction_port,
                background=background, file_delivery=file_delivery,
            )
            self.context.tool_catalog = services.catalog
            self.context.tool_executor = services.executor

            stats = self.runtime.telemetry.start_turn(session_id=self.context.session_id)
            previous_stats = self.context._turn_stats
            self.context._turn_stats = stats
            status = "failed"

            try:
                with (
                    self.runtime.diagnostics.scope(),
                    self.conversation.activate(),
                    use_agent_turn(turn=turn),
                ):
                    result = await turn.run()
                    status = result.state.name.lower()

                    if result.state is not TurnState.WAITING_BACKGROUND:
                        self.event_sink.emit(event=TurnCompleted(text=result.text, interrupted=result.interrupted))

                    return result
            except asyncio.CancelledError:
                status = turn.state.name.lower()
                raise
            finally:
                self.context._turn_stats = previous_stats
                self.runtime.telemetry.end_turn(stats=stats, status=status)

    def replace_conversation(self, conversation: ModelConversation) -> None:
        """Replace the provider conversation and synchronized model state"""
        self.conversation = conversation
        self.model = conversation.selection
        self.context.api_session = conversation.session
        self.context.conversation = conversation

    async def save_subagent_run(self, *, run_id: str) -> tuple[ArchiveReference, ...]:
        """Commit the combined subagent completion state before delivering results"""
        return await self.session_service.save_subagent_run(session=self.session, run_id=run_id)

    def replace_session(self, session: Session) -> None:
        """Replace the persisted session and its context metadata"""
        self.session = session
        self.session_service.track(session=session)
        self._recorder.replace_session(session=session)
        self.context.subagent_activity.bind_session(session=session)
        self.context.save_subagent_run = self.save_subagent_run
        self.context.plan_dir = str(self.session_service.location(session=session, create=True))
        self.context.step_tracker.clear()

        if self.context.session_id != session.id and self.context.plan_service is not None:
            self.context.plan_service.relocate(directory=Path(self.context.effective_plan_dir))

        self.context.session_id = session.id

    async def close(self) -> None:
        """Cancel owned background tasks and close the provider conversation"""
        if self._closed:
            return

        self._closed = True
        tasks = list(self.context.background_tasks)
        self.context.background_tasks.clear()

        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            await self.conversation.close()
        finally:
            self.context.result_cache.close()
