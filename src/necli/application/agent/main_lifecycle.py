from collections.abc import Callable
from dataclasses import dataclass, field

from necli.application.agent.context import AgentContext
from necli.application.agent.engine import PreparedAgentTurn
from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.interactive_services import InteractiveServices
from necli.application.agent.loop_kernel import LoopOutcome, RunBudget, ToolCatalogView
from necli.application.agent.main_policies import ContinuationFactory, ModelDelivery
from necli.application.agent.messages import build_first_message
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.turn import mark_background_wait
from necli.application.agent.working import (
    begin_working_round,
    continue_working_round,
    finish_working_round,
)
from necli.application.prompts.context import format_conversation_context
from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.sessions.service import SessionService
from necli.application.sessions.session import Session
from necli.core.models.agent import TurnResult, TurnState
from necli.core.models.agent_events import PlanUpdated, RoundProgressEvent
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ImageInput, ModelRequest
from necli.core.ports.background import BackgroundManager
from necli.core.ports.hooks import HookPort
from necli.core.ports.model import ModelConversation


def start_working_round(*, ctx, model, background_resume):
    """Publish a new working round or resume the existing background round"""
    if background_resume:
        mark_background_wait()
        continue_working_round(ctx=ctx, model=model, message_num=1)
    else:
        begin_working_round(ctx=ctx, model=model, message_num=1)


@dataclass
class MainLifecycle:
    """Own preparation and completion independently of response delivery"""

    context: AgentContext
    conversation: ModelConversation
    model: str
    session: Session | None
    delivery: ModelDelivery
    continuation: ContinuationFactory
    prompt_hooks: Callable
    execute_batch: Callable
    hooks: HookPort
    background: BackgroundManager
    working_round: Callable | None = None
    services: HeadlessTurnState | InteractiveServices = field(init=False)
    session_service: SessionService | None = None

    async def prepare(self, *, request: AgentRunRequest) -> PreparedAgentTurn | TurnResult:
        """Prepare current context and one canonical request for the shared kernel"""
        ctx = self.context

        if request.background_resume and ctx.has_running_subagents():
            mark_background_wait()
            ctx.waiting_for_background = True
            ctx.event_handler.emit(event=RoundProgressEvent(kind="waiting"))
            return TurnResult(text="", state=TurnState.WAITING_BACKGROUND)

        ctx.conversation = self.conversation
        ctx.background_manager = self.background
        ctx.waiting_for_background = False

        if self.session is not None:
            location = self.session_service.location(session=self.session, create=True)

            if ctx.session_id and ctx.session_id != self.session.id and ctx.plan_service is not None:
                ctx.plan_service.relocate(directory=location)

            ctx.plan_dir = str(location)
            ctx.session_id = self.session.id

        ctx.reset_interrupt()
        user_message = request.request.text
        runtime_events = list(request.runtime_events)

        if not request.background_resume:
            extra_context = self.prompt_hooks(user_message=user_message, ctx=ctx, hooks=self.hooks)

            if extra_context is None:
                return TurnResult(text="", state=TurnState.COMPLETED)

            if extra_context:
                runtime_events.append(format_runtime_event("user_prompt_hook", extra_context))

        if ctx.has_running_subagents():
            runtime_events.append(format_runtime_event(
                "subagents_working",
                "Delegated work is still running. Respond to the user's new message "
                "without duplicating their work. Prefer one direct answer. The tasks tool "
                "can inspect progress. After answering, wait for their results",
            ))

        if ctx.plan_service is not None and ctx.plan is None:
            loaded_plan = ctx.plan_service.load()

            if loaded_plan and not loaded_plan.is_complete:
                ctx.plan = loaded_plan
                ctx.event_handler.emit(event=PlanUpdated(plan=ctx.plan))

        if request.history:
            runtime_events.append(format_conversation_context(history=request.history))

        if request.is_continuation:
            message = user_message
        else:
            session_dir = None

            if self.session is not None:
                session_dir = str(self.session_service.location(session=self.session))

            message = await build_first_message(user_text=user_message, history=None, session_dir=session_dir, context=ctx, format_context=format_conversation_context)

        if request.user_initiated and not request.background_resume:
            interruptions = self.background.consume_interruptions()

            if interruptions:
                interruption_notice = "\n\n".join(interruptions)
                message = f"{interruption_notice}\n\n{message}"

                if self.session is not None:
                    self.session.add_runtime_event(content=format_runtime_event("tasks_interrupted", interruption_notice), model=self.model)

        # Keep queued skills for the next real user turn, not continuation/resume turns.
        if not request.is_continuation and not request.background_resume and ctx.skills is not None:
            runtime_events.extend(ctx.skills.consume_messages())

        if self.session is not None:
            for event in runtime_events:
                self.session.add_runtime_event(content=event, model=self.model)

        if self.working_round is not None:
            self.working_round(ctx=ctx, model=self.model, background_resume=request.background_resume)

        adapter = await self.delivery.create(
            canonical_request=ModelRequest(
                messages=tuple(ModelMessage(role="user", content=event) for event in runtime_events)
                + (ModelMessage(role="user", content=message),),
                system_prompt="",
                images=tuple(ImageInput(path=str(image)) for image in request.request.images),
                background_notifications=tuple(request.background_notifications or ()),
                result_cache=ctx.result_cache,
                routing_state=ctx.routing_state,
            ),
            request=request,
            context=ctx,
            conversation=self.conversation,
            model=self.model,
            session=self.session,
        )
        self.services = self.continuation(adapter=adapter, context=ctx, conversation=self.conversation, execute_batch=self.execute_batch, hooks=self.hooks, background=self.background)
        return PreparedAgentTurn(profile=self.services.profile(), catalog=ToolCatalogView(get_schemas=self.services.get_schemas), budget=RunBudget(max_iterations=None))

    def finish(self, *, request: AgentRunRequest, outcome: LoopOutcome) -> TurnResult:
        """Return the prepared policy's completed turn result"""
        result = self.services.finish(request=request, outcome=outcome)

        if self.context.has_running_subagents() and not self.context.waiting_for_background:
            finish_working_round(ctx=self.context)

        return result

    def cancel(self) -> TurnResult:
        """Apply the prepared policy's interruption recording and propagation"""
        return self.services.cancel()
