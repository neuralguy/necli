from dataclasses import dataclass, replace
from typing import Callable

from necli.core.models.agent_events import AgentNotice, ModelResponseReceived, RoundProgressEvent, StreamChunkReceived, StreamLifecycleEvent, ToolCommandReceived
from necli.application.agent.messages import _build_result_extras, build_structured_tool_results, is_api_proxy_error, is_likely_truncated, MAX_PROXY_ERROR_RETRIES, MAX_TRUNCATION_RETRIES
from necli.application.agent.stream_execution import StreamAwareExecutor
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.agent.turn import mark_tool_execution
from necli.core.models.agent import TurnResult, TurnState
from necli.application.agent.lifecycle_operations import handle_hard_interrupt
from necli.application.agent import lifecycle_operations
from necli.application.agent.working import finish_working_round, wait_for_background
from necli.application.agent.loop_kernel import LoopStop, RunProfile, finish_text, has_work_calls
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ImageInput
from necli.application.prompts.context import INCOMPLETE_RESPONSE_CONTINUATION, TOKEN_LIMIT_CONTINUATION
from necli.core.ports.background import BackgroundManager
from necli.core.ports.hooks import HookPort
from necli.core.models.agent import AgentMode
from necli.application.tools.tool_calls import build_repeat_tool_notice, tool_call_identity


def recorded_continuation(*, adapter, context, conversation, execute_batch, hooks: HookPort, background: BackgroundManager):
    """Create fresh recorded continuation operations for the acquired live adapter"""
    return InteractiveServices(
        adapter=adapter,
        clean=lifecycle_operations.clean_for_save,
        dedupe=lifecycle_operations.dedupe_tool_calls,
        collect_images=lifecycle_operations.collect_image_paths,
        partition_background=lifecycle_operations.partition_background_results,
        stop_hooks=lifecycle_operations.fire_stop_hooks,
        refresh_status=lifecycle_operations.refresh_agent_status,
        execute_batch=execute_batch,
        stop_hook_limit=3,
        hooks=hooks,
        background=background,
    )


@dataclass
class InteractiveServices:
    """Preserve interactive per-round operations around one canonical request adapter"""

    adapter: StreamRequestAdapter
    clean: Callable
    dedupe: Callable
    collect_images: Callable
    partition_background: Callable
    stop_hooks: Callable
    refresh_status: Callable
    execute_batch: Callable
    stop_hook_limit: int
    hooks: HookPort
    background: BackgroundManager
    iteration: int = 0
    auto_continue_count: int = 0
    proxy_error_retries: int = 0
    truncated_retries: int = 0
    stop_hook_count: int = 0
    previous_executed: list | None = None
    repeat_tool_notice: str = ""
    final_text: str = ""
    used_tools: bool = False
    response: object | None = None

    def profile(self) -> RunProfile:
        """Bind each round operation to the canonical shared-loop ports"""
        return RunProfile(name="interactive", model=self.adapter, executor=StreamAwareExecutor(current_state=self.current_state, execute_batch=self.execute), policy=self, conversation=self, has_tool_results=self.has_tool_results)

    def current_state(self):
        """Read the latest speculative execution state from its owner"""
        return self.adapter.execution_state

    def has_tool_results(self) -> bool:
        """Report inline results that still require a tool-result follow-up"""
        return bool(self.current_state().inline_results)

    def get_schemas(self):
        """Read the current context's tool catalog for each request"""
        return self.adapter.ctx.tool_catalog.descriptors(mode=AgentMode(value=self.adapter.ctx.mode))

    def before_request(self, *, iteration):
        """Record the round number before its canonical model request"""
        self.iteration = iteration
        return None

    def append_assistant(self, *, response):
        """Retain the response for policy and session operations without provider persistence"""
        self.response = response

    def save_assistant(self, *, text):
        """Record one assistant message in the user-visible session"""
        session = self.adapter.session

        if session is None:
            return None

        return session.add_assistant_message(content=text, model=self.adapter.model or "", usage=self.response.usage_metadata, reasoning=self.response.response_metadata.get("reasoning_content", ""))

    def next_request(self, *, text, images=(), tool_results=(), extras=None, background_notifications=()):
        """Replace follow-up fields on the adapter's single canonical request source"""
        self.adapter.canonical_request = replace(self.adapter.canonical_request, messages=(ModelMessage(role="user", content=text),), images=tuple(ImageInput(path=str(image)) for image in images), tool_results=tuple(tool_results), extras=extras or {}, background_notifications=tuple(background_notifications), persist_text=None)

    def retry(self, *, text, detail, save_text, system=False):
        """Record a continuation and prepare its request without sending it"""
        if detail:
            self.adapter.ctx.event_handler.emit(event=RoundProgressEvent(kind="retry", detail=detail))

        self.save_assistant(text=save_text)

        if system and self.adapter.session is not None:
            self.adapter.session.add_system_message(content=text, model=self.adapter.model or "")

        self.next_request(text=text)
        return True

    def should_continue(self, *, response, calls):
        """Select tool follow-up, bounded retry, background delivery or final completion"""
        ctx = self.adapter.ctx
        text = response.content
        metadata = response.response_metadata

        if is_api_proxy_error(text=text):
            calls.clear()
            if self.proxy_error_retries < MAX_PROXY_ERROR_RETRIES:
                self.proxy_error_retries += 1
                return self.retry(text="continue", detail="api_error", save_text=text)
            # A proxy repeatedly returning its own error message must not
            # leave an interactive session in an infinite model loop.
        else:
            self.proxy_error_retries = 0

        if ctx.interrupted and not any(result.fatal for result in self.current_state().inline_results):
            for call in calls:
                ctx.event_handler.emit(event=ToolCommandReceived(call=call, outcome="skipped_interrupted"))

            ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
            ctx.conversation.close_pending_calls(reason="interrupted")
            self.final_text = self.clean(text=text).strip()
            self.save_assistant(text=self.final_text)
            finish_working_round(ctx=ctx, force=True)
            return False

        identities = {tool_call_identity(call=call) for call in calls}

        for call in self.current_state().inline_calls:
            identity = tool_call_identity(call=call)

            if identity not in identities:
                calls.append(call)
                identities.add(identity)

        calls[:] = self.dedupe(calls=calls)

        if calls:
            self.auto_continue_count = 0

            if has_work_calls(calls=calls, catalog=ctx.tool_catalog):
                self.stop_hook_count = 0

        self.repeat_tool_notice = build_repeat_tool_notice(previous_executed=self.previous_executed, calls=calls)
        self.previous_executed = []

        if calls or self.has_tool_results():
            self.used_tools = True
            return True

        hit_limit = str(metadata.get("finish_reason") or "").lower() in {"length", "max_tokens", "max_output_tokens"}
        reasoning_only = bool(metadata.get("reasoning_content", "").strip() and not self.clean(text=text).strip())

        if (metadata.get("stream_incomplete", False) or hit_limit or reasoning_only) and self.auto_continue_count < 3:
            self.auto_continue_count += 1
            detail = ""

            if metadata.get("stream_incomplete", False):
                detail = "stream_incomplete"

            return self.retry(text=INCOMPLETE_RESPONSE_CONTINUATION, detail=detail, save_text=self.clean(text=text).strip(), system=True)

        if is_likely_truncated(text=text) and self.truncated_retries < MAX_TRUNCATION_RETRIES:
            self.truncated_retries += 1
            return self.retry(text=TOKEN_LIMIT_CONTINUATION, detail="response_truncated", save_text=text, system=True)

        notice, notifications = self.partition_background(results=self.background.drain(), context=ctx)

        if notice or notifications:
            self.save_assistant(text=self.clean(text=text).strip())
            ctx.step_tracker.reset()
            self.next_request(text="", tool_results=(), extras=notice, background_notifications=notifications)
            return True

        if not self.used_tools:
            return self.complete(text=text, explicit=False)

        return self.retry(text="Continue executing the task or end the turn by calling finish with the final text", detail="finish_required", save_text=self.clean(text=text).strip(), system=True)

    def complete(self, *, text, explicit=True):
        """Apply stop hooks to a chat response or explicit completion"""
        ctx = self.adapter.ctx
        self.final_text = self.clean(text=text).strip()
        blocked, continuation = self.stop_hooks(final_text=self.final_text, ctx=ctx, hooks=self.hooks, stop_hook_count=self.stop_hook_count)

        if blocked and self.stop_hook_count < self.stop_hook_limit:
            self.stop_hook_count += 1
            self.adapter.ctx.event_handler.emit(event=RoundProgressEvent(kind="retry", detail="stop_hook"))

            if explicit:
                self.adapter.canonical_request = replace(self.adapter.canonical_request, extras=continuation)
            else:
                self.next_request(text=continuation)

            return True

        if blocked:
            ctx.event_handler.emit(event=RoundProgressEvent(kind="finish", detail="stop_hook_limit"))

        self.save_assistant(text=self.final_text)

        if explicit:
            ctx.event_handler.emit(event=StreamLifecycleEvent(kind="started", model=self.adapter.model or "", index=self.iteration))
            ctx.event_handler.emit(event=StreamLifecycleEvent(kind="finished", model=self.adapter.model or "", index=self.iteration, text=self.final_text))
            ctx.event_handler.emit(event=ModelResponseReceived(text=self.final_text))

        finish_working_round(ctx=ctx)
        return False

    async def execute(self, *, calls):
        """Filter remaining calls by mode and execute one registered tool batch"""
        ctx = self.adapter.ctx
        results = []
        executed_pairs = []

        if calls:
            mark_tool_execution()
            results = await self.execute_batch(calls=calls, event_handler=ctx.event_handler, context=ctx)
            executed_pairs = list(zip(calls, results, strict=False))

        self.previous_executed = [(call, result.status == "ok") for call, result in executed_pairs]
        return results

    def append_tool_results(self, *, native_calls, results, calls):
        """Persist the complete session round and prepare the canonical tool follow-up"""
        ctx = self.adapter.ctx
        response = self.response
        saved = self.save_assistant(text=response.content)
        structured = build_structured_tool_results(results=results, calls=calls, round_index=self.iteration, context=ctx)
        session = self.adapter.session

        if session is not None:
            recorded_calls = native_calls

            if not recorded_calls:
                recorded_calls = [{"id": call.id, "name": call.tool_name, "args": call.args} for call in calls]

            session.add_tool_call_message(tool_calls=recorded_calls, model=self.adapter.model or "")
            session.add_tool_result(content="", model=self.adapter.model or "", tool_results=structured)

        if any(result.fatal for result in results):
            return

        self.refresh_status(ctx=ctx)

        try:
            visible = self.clean(text=response.content).strip()

            if visible:
                message_id = None

                if saved is not None:
                    message_id = saved.id

                ctx.event_handler.emit(event=StreamChunkReceived(text=visible, kind="tool_prefix", message_id=message_id))
        except Exception as error:
            ctx.diagnostics.record(level="ERROR", event_name="stream.tool_prefix.error", message=str(error), values={})

        extras = _build_result_extras(working_dir=ctx.working_dir, step_tracker=ctx.step_tracker, ctx=ctx)
        notice = ""
        notifications = []

        if finish_text(results=results) is None and not any(result.data.get("wait_for_background") for result in results):
            notice, notifications = self.partition_background(results=self.background.drain(), context=ctx)

        for addition in (notice, self.repeat_tool_notice):
            if addition:
                if extras:
                    extras = f"{extras}\n\n{addition}"
                else:
                    extras = addition

        ctx.step_tracker.reset()
        self.next_request(text="", images=self.collect_images(results=results), tool_results=structured, extras=extras, background_notifications=notifications)

    def after_tools(self, *, response, calls, results):
        """Stop on a fatal tool result only after the full session round is recorded"""
        fatal = next((result for result in results if result.fatal), None)

        if fatal is not None:
            self.final_text = fatal.output
            finish_working_round(ctx=self.adapter.ctx)
            return LoopStop(reason="fatal_tool")

        if wait_for_background(ctx=self.adapter.ctx, results=results):
            self.adapter.conversation.record_tool_results(results=self.adapter.canonical_request.tool_results)
            return LoopStop(reason="waiting_background")

        text = finish_text(results=results)

        if text is not None:
            if not self.complete(text=text):
                self.adapter.conversation.record_tool_results(results=self.adapter.canonical_request.tool_results)
                response.content = self.final_text
                return LoopStop(reason="complete")

        return None

    def finish(self, *, request, outcome) -> TurnResult:
        """Return the recorded continuation policy's final text"""
        if outcome.stop_reason == "waiting_background":
            return TurnResult(text="", state=TurnState.WAITING_BACKGROUND)

        return TurnResult(text=self.final_text, state=TurnState.COMPLETED)

    def cancel(self) -> TurnResult:
        """Record an unsaved partial response and close interrupted calls"""
        if not self.adapter.cancelled and self.response is not None:
            text = handle_hard_interrupt(session=self.adapter.session, full_response=self.response.content, model=self.adapter.model, last_usage=self.response.usage_metadata, ctx=self.adapter.ctx)
        else:
            self.adapter.ctx.tool_cancel_scope = None
            self.adapter.conversation.close_pending_calls(reason="hard interrupt")
            finish_working_round(ctx=self.adapter.ctx, force=True)
            self.adapter.ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
            text = "[Interrupted]"

        self.adapter.ctx.interrupted = True
        return TurnResult(text=text, state=TurnState.INTERRUPTED, interrupted=True)

    def append_assistant_only(self, *, response):
        """Leave provider history with the canonical conversation after policy recording"""
        return None
