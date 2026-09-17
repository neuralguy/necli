"""Owns the lifecycle of one logical agent run

Classes:
    AgentRun - Coordinates a conversation, execution context, turns, and cleanup for one agent run
        __init__ - Initializes the run state and its provider conversation
        execute - Executes one headless request through the run context
        execute_interactive - Executes one interactive request through the run context
        _execute_turn - Serializes and executes an operation as one agent turn
        replace_conversation - Replaces the provider conversation and synchronized model state
        replace_session - Replaces the persisted session and its context metadata
        close - Cancels owned background tasks and closes the provider conversation
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from agent.context import AgentContext, get_current_context, use_agent_context
from agent.conversation import ModelConversation
from agent.models import AgentMode, ModelSelection, TurnResult, UserRequest
from agent.runtime import AgentRuntime
from agent.turn import AgentTurn, use_agent_turn
from tools.runtime.background import use_background_supervisor
from tools.runtime.models import BackgroundTaskNotification
from tools.runtime.result_cache import ResultCache, use_result_cache


class AgentRun:
    """Owns conversation, context, serialization and cleanup for one run"""

    def __init__(
        self,
        runtime: AgentRuntime,
        model: ModelSelection,
        working_directory: Path,
        mode: AgentMode = AgentMode.AGENT,
        *,
        session=None,
        conversation: ModelConversation | None = None,
        event_sink: object | None = None,
    ) -> None:
        """Initialize the run state and its provider conversation"""
        self.runtime = runtime
        self.session = session
        self.model = model
        self.working_directory = working_directory
        self.mode = mode
        if conversation is None:
            conversation = runtime.model_gateway.open_conversation(selection=model)

        self.conversation = conversation

        if event_sink is None:
            event_sink = runtime.event_sink

        self.event_sink = event_sink
        self.result_cache = ResultCache()
        self.context = AgentContext(
            working_dir=str(working_directory),
            mode=mode.value,
            event_handler=self.event_sink,
            api_session=self.conversation.session,
            result_cache=self.result_cache,
        )
        self._turn_lock = asyncio.Lock()
        self._closed = False

    async def execute(
        self,
        request: UserRequest,
        *,
        on_chunk=None,
        history=None,
    ) -> TurnResult:
        """Execute one headless request through the run context"""
        from agent.loop import _run_agent_impl

        async def operation() -> str:
            """Run the headless execution implementation for this request"""
            return await _run_agent_impl(
                user_message=request.text,
                model=self.model.display_name or self.model.model_id,
                on_chunk=on_chunk,
                working_dir=str(self.working_directory),
                history=history,
                images=list(request.images),
                event_handler=self.event_sink,
            )

        return await self._execute_turn(operation=operation)

    async def execute_interactive(
        self,
        request: UserRequest,
        *,
        is_continuation: bool = False,
        history=None,
        background_resume: bool = False,
        background_notifications: list[BackgroundTaskNotification] | None = None,
        event_sink: object | None = None,
    ) -> TurnResult:
        """Execute one interactive request through the run context"""
        from agent.loop import _run_agent_interactive_impl

        if event_sink is not None:
            self.event_sink = event_sink
            self.context.event_handler = event_sink

        async def operation() -> str:
            """Run the interactive execution implementation for this request"""
            return await _run_agent_interactive_impl(
                user_message=request.text,
                model=self.model.display_name or self.model.model_id,
                working_dir=str(self.working_directory),
                is_continuation=is_continuation,
                session=self.session,
                history=history,
                images=list(request.images),
                mode=self.mode.value,
                background_resume=background_resume,
                background_notifications=background_notifications,
                event_handler=self.event_sink,
            )

        return await self._execute_turn(operation=operation)

    async def _execute_turn(self, operation: Callable[[], Awaitable[str]]) -> TurnResult:
        """Serialize and execute an operation as one agent turn"""
        if self._closed:
            raise RuntimeError("agent run is closed")

        async with self._turn_lock:
            turn = AgentTurn(
                operation=operation,
                is_interrupted=lambda: self.context.interrupted,
            )
            background = self.runtime.background_supervisor

            with (
                self.conversation.activate(),
                use_agent_context(self.context),
                use_agent_turn(turn),
                use_background_supervisor(background),
                use_result_cache(self.result_cache),
            ):
                result = await turn.run()
                current = get_current_context()

                if current is not None:
                    self.context = current

            return result

    def replace_conversation(self, conversation: ModelConversation) -> None:
        """Replace the provider conversation and synchronized model state"""
        self.conversation = conversation
        self.model = conversation.selection
        self.context.api_session = conversation.session

    def replace_session(self, session) -> None:
        """Replace the persisted session and its context metadata"""
        self.session = session
        self.context.session_id = getattr(session, "id", "")
        self.context.plan_dir = str(getattr(session, "dir", "") or "")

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

        await self.conversation.close()
