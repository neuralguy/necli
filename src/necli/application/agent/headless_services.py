import asyncio
from dataclasses import replace

from necli.application.agent.lifecycle_operations import emit_autoprune_statuses, clean_for_save, fire_stop_hooks, collect_image_paths, partition_background_results, dedupe_tool_calls
from necli.core.models.agent_events import RoundProgressEvent
from necli.application.agent.messages import gather_proof, is_likely_truncated, MAX_TRUNCATION_RETRIES, _build_result_extras, build_structured_tool_results
from necli.core.models.streaming import Completed
from necli.application.prompts.context import FINISH_REQUIRED_CONTINUATION, INCOMPLETE_RESPONSE_CONTINUATION, TOKEN_LIMIT_CONTINUATION
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.turn import mark_model_request, mark_response_processing, mark_tool_execution
from necli.application.agent.working import wait_for_background
from necli.core.models.agent import TurnResult, TurnState
from necli.application.agent.loop_kernel import LoopStop, RunProfile, finish_text, has_work_calls
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ImageInput
from necli.core.models.agent import AgentMode, TokenUsage
from necli.core.ports.background import BackgroundManager
from necli.core.ports.hooks import HookPort
from necli.application.tools.tool_calls import build_repeat_tool_notice


class CallbackDelivery:
    """Acquire canonical callback delivery and unrecorded continuation policy"""

    async def create(self, *, canonical_request, request, context, conversation, model, session):
        """Bind callback delivery and prompt construction to current run state"""
        proof = await gather_proof(working_dir=context.working_dir)
        mode = AgentMode(value=context.mode)
        assembler = context.prompt_assembler
        prompt_context = assembler.assemble(proof=proof, mode=mode, working_dir=context.working_dir)
        canonical_request = replace(canonical_request, system_prompt=context.prompt_builder.build(context=prompt_context))

        async def publish_response(*, event):
            """Publish canonical events and pruning status once per response"""
            if isinstance(event, Completed):
                emit_autoprune_statuses(ctx=context, api_result=dict(event.metadata))

            context.event_handler.emit(event=event)

        return CanonicalModelRequestAdapter(conversation=conversation, canonical_request=canonical_request, on_chunk=request.on_chunk, on_event=publish_response)


def unrecorded_continuation(*, adapter, context, conversation, execute_batch, hooks: HookPort, background: BackgroundManager):
    """Create fresh unrecorded continuation state for the acquired model adapter"""
    return HeadlessTurnState(context=context, model=adapter, conversation=conversation, execute_batch=execute_batch, hooks=hooks, background=background)


class HeadlessTurnState:
    """Hold per-turn policy, tool and canonical request state"""

    def __init__(self, *, context, model, conversation, execute_batch, hooks: HookPort, background: BackgroundManager):
        """Store dependencies and initialize continuation state"""
        self.execute_batch = execute_batch
        self.hooks = hooks
        self.background = background
        self.context = context
        self.model = model
        self.conversation = conversation
        self.iteration = 0
        self.stop_hook_count = 0
        self.truncated_retries = 0
        self.auto_continue_count = 0
        self.previous_executed = None
        self.results = []
        self.repeat_tool_notice = ""
        self.used_tools = False
        self.finished = ""

    def profile(self):
        """Build shared-loop ports bound to this turn's operations"""
        return RunProfile(name="main", model=self.model, executor=self, policy=self, conversation=self)

    def get_schemas(self):
        """Return the live canonical tool catalog"""
        return tuple(self.context.tool_catalog.descriptors(mode=AgentMode(value=self.context.mode)))

    def before_request(self, *, iteration):
        """Record model-request lifecycle state"""
        self.iteration = iteration
        mark_model_request()
        return None

    def should_continue(self, *, response, calls):
        """Apply headless retry and completion policy to one completed response"""
        mark_response_processing()
        text = sanitize_response(response.content)

        calls[:] = dedupe_tool_calls(calls=calls)

        if calls:
            self.auto_continue_count = 0
            self.used_tools = True

            if has_work_calls(calls=calls, catalog=self.context.tool_catalog):
                self.stop_hook_count = 0

            self.repeat_tool_notice = build_repeat_tool_notice(previous_executed=self.previous_executed, calls=calls)
            return True

        hit_limit = str(response.response_metadata.get("finish_reason") or "").lower() in {"length", "max_tokens", "max_output_tokens"}

        if not response.response_metadata.get("stream_incomplete", False) and hit_limit and self.auto_continue_count < 3:
            self.auto_continue_count += 1
            self.next_request(text=INCOMPLETE_RESPONSE_CONTINUATION)
            return True

        if not response.response_metadata.get("stream_incomplete", False) and is_likely_truncated(text=text) and self.truncated_retries < MAX_TRUNCATION_RETRIES:
            self.truncated_retries += 1
            self.next_request(text=TOKEN_LIMIT_CONTINUATION)
            return True

        if not self.used_tools:
            return self.complete(text=text, explicit=False)

        self.next_request(text=FINISH_REQUIRED_CONTINUATION)
        return True

    def complete(self, *, text, explicit=True):
        """Apply stop hooks to a chat response or explicit completion"""
        final_text = clean_for_save(text=text).strip()
        blocked, continuation = fire_stop_hooks(final_text=final_text, ctx=self.context, hooks=self.hooks, stop_hook_count=self.stop_hook_count)

        if blocked and self.stop_hook_count < 3:
            self.stop_hook_count += 1

            if explicit:
                self.model.canonical_request = replace(self.model.canonical_request, extras=continuation)
            else:
                self.next_request(text=continuation)

            self.context.event_handler.emit(event=RoundProgressEvent(kind="retry", detail="stop_hook"))
            return True

        if blocked:
            self.context.event_handler.emit(event=RoundProgressEvent(kind="finish", detail="stop_hook_limit"))

        self.finished = final_text
        return False

    def after_tools(self, *, response, calls, results):
        """Stop on a fatal result after preparing the canonical follow-up"""
        for result in results:
            if result.fatal:
                self.finished = result.output
                return LoopStop(reason="fatal_tool")

        if wait_for_background(ctx=self.context, results=results):
            self.conversation.record_tool_results(results=self.model.canonical_request.tool_results)
            return LoopStop(reason="waiting_background")

        text = finish_text(results=results)

        if text is not None:
            if not text:
                text = self.finished

            if not self.complete(text=text):
                self.conversation.record_tool_results(results=self.model.canonical_request.tool_results)
                response.content = self.finished
                return LoopStop(reason="complete")

        return None

    async def execute(self, *, calls):
        """Execute one selected tool batch and prepare follow-up request data"""
        mark_tool_execution()
        self.results = await self.execute_batch(calls=calls, event_handler=self.context.event_handler, context=self.context)
        self.previous_executed = [(call, result.status == "ok") for call, result in zip(calls, self.results, strict=False)]
        image_paths = collect_image_paths(results=self.results)
        background_notice = ""
        background_notifications = []

        if not self.context.has_running_subagents() and finish_text(results=self.results) is None and not any(result.data.get("wait_for_background") for result in self.results):
            background_notice, background_notifications = partition_background_results(results=self.background.drain(), context=self.context)

        extras = _build_result_extras(working_dir=self.context.working_dir, step_tracker=self.context.step_tracker, ctx=self.context)

        if background_notice:
            if extras:
                extras = f"{extras}\n\n{background_notice}"
            else:
                extras = background_notice

        if self.repeat_tool_notice:
            if extras:
                extras = f"{extras}\n\n{self.repeat_tool_notice}"
            else:
                extras = self.repeat_tool_notice

        self.next_request(text="", images=image_paths, tool_results=build_structured_tool_results(results=self.results, calls=calls, round_index=self.iteration, context=self.context), extras=extras, background_notifications=background_notifications)
        self.context.step_tracker.reset()
        return self.results

    def append_assistant(self, *, response):
        """Retain the latest answer without duplicating canonical response persistence"""
        text = clean_for_save(text=sanitize_response(response.content)).strip()

        if text:
            self.finished = text

    def append_tool_results(self, *, native_calls, results, calls):
        """Leave native assistant-call persistence to the canonical request invocation"""
        return None

    def append_assistant_only(self, *, response):
        """Leave policy retry response persistence to the canonical request invocation"""
        return None

    def next_request(self, *, text, images=(), tool_results=(), extras=None, background_notifications=()):
        """Replace canonical request state for the next shared-loop iteration"""
        self.model.canonical_request = replace(self.model.canonical_request, messages=(ModelMessage(role="user", content=text),), system_prompt="", images=tuple(ImageInput(path=str(image)) for image in images), tool_results=tuple(tool_results), extras=extras or {}, background_notifications=tuple(background_notifications), persist_text=text or None)

    def cancel(self) -> TurnResult:
        """Close pending calls and propagate cancellation to the caller"""
        self.conversation.close_pending_calls(reason="headless cancellation")
        raise asyncio.CancelledError

    def finish(self, *, request, outcome):
        """Return the final result using captured stop-hook output"""
        if outcome.stop_reason == "waiting_background":
            return TurnResult(text="", state=TurnState.WAITING_BACKGROUND, tool_results=tuple(self.results))

        usage = outcome.response.usage_metadata
        return TurnResult(text=self.finished, state=TurnState.COMPLETED, usage=TokenUsage(input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0), cache_read_tokens=usage.get("cache_read_tokens", 0)), tool_results=tuple(self.results))
