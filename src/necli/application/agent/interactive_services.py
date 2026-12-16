from collections.abc import Callable
from dataclasses import dataclass, replace

from necli.application.agent import lifecycle_operations
from necli.application.agent.lifecycle_operations import handle_hard_interrupt
from necli.application.agent.loop_kernel import LoopStop, RunProfile, finish_text, has_work_calls
from necli.application.agent.messages import _build_result_extras, build_structured_tool_results
from necli.application.agent.stream_execution import StreamAwareExecutor
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.agent.turn import mark_tool_execution
from necli.application.agent.working import (
    background_work_pending,
    begin_background_wait,
    finish_working_round,
    wait_for_background,
)
from necli.application.prompts.context import (
    FINISH_REQUIRED_CONTINUATION,
    OUTPUT_LIMIT_CONTINUATION,
    REASONING_LIMIT_CONTINUATION,
)
from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.tools.tool_calls import tool_call_identity
from necli.core.models.agent import AgentMode, TurnResult, TurnState
from necli.core.models.agent_events import (
    AgentNotice,
    ModelResponseReceived,
    RoundProgressEvent,
    StreamChunkReceived,
    StreamLifecycleEvent,
    ToolCommandReceived,
)
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ImageInput
from necli.core.ports.background import BackgroundManager
from necli.core.ports.hooks import HookPort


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
    stop_hook_count: int = 0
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
        text = self.clean(text=response.content).strip()

        if text:
            self.final_text = text

    def save_assistant(self, *, text, intermediate: bool = False):
        """Record one assistant message in the user-visible session"""
        session = self.adapter.session

        if session is None:
            return None

        usage_metadata = self.response.usage_metadata
        usage = {
            "input": usage_metadata.get("input_tokens", 0),
            "output": usage_metadata.get("output_tokens", 0),
            "cache_read": usage_metadata.get("cache_read_tokens", 0),
        }

        return session.add_assistant_message(
            content=text, model=self.adapter.model or "", usage=usage,
            reasoning=self.response.response_metadata.get("reasoning_content", ""), intermediate=intermediate,
        )

    def next_request(self, *, text, images=(), tool_results=(), extras=None, background_notifications=()):
        """Replace follow-up fields on the adapter's single canonical request source"""
        self.adapter.canonical_request = replace(self.adapter.canonical_request, messages=(ModelMessage(role="user", content=text),), images=tuple(ImageInput(path=str(image)) for image in images), tool_results=tuple(tool_results), extras=extras or {}, background_notifications=tuple(background_notifications), persist_text=None)

    def retry(self, *, text, detail, save_text):
        """Record a synthetic user-role continuation in both live and restorable history."""
        if detail:
            self.adapter.ctx.event_handler.emit(event=RoundProgressEvent(kind="retry", detail=detail))

        self.save_assistant(text=save_text)
        if self.adapter.session is not None:
            self.adapter.session.add_runtime_event(content=text, model=self.adapter.model or "")
        self.next_request(text=text)
        return True

    def should_continue(self, *, response, calls):
        """Select tool follow-up, bounded retry, background delivery or final completion"""
        ctx = self.adapter.ctx
        text = response.content
        metadata = response.response_metadata

        if ctx.interrupted and not any(result.fatal for result in self.current_state().inline_results):
            for call in calls:
                ctx.event_handler.emit(event=ToolCommandReceived(call=call, outcome="skipped_interrupted"))

            ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
            ctx.conversation.close_pending_calls(reason="interrupted by user")
            self.final_text = self.clean(text=text).strip()
            if self.final_text:
                self.save_assistant(text=self.final_text)
                if self.adapter.session is not None:
                    self.adapter.session.add_runtime_event(
                        content=format_runtime_event("response_interrupted", "Interrupted by user"),
                        model=self.adapter.model or "",
                    )
                ctx.conversation.session.add_user(
                    content=format_runtime_event("response_interrupted", "Interrupted by user"), synthetic=True,
                )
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

        if calls or self.has_tool_results():
            self.used_tools = True
            return True

        hit_limit = str(metadata.get("finish_reason") or "").lower() in {"length", "max_tokens", "max_output_tokens"}
        reasoning_only = bool(metadata.get("reasoning_content", "").strip() and not self.clean(text=text).strip())

        if not metadata.get("stream_incomplete", False) and (hit_limit or reasoning_only) and self.auto_continue_count < 3:
            self.auto_continue_count += 1
            instruction = REASONING_LIMIT_CONTINUATION if reasoning_only else OUTPUT_LIMIT_CONTINUATION
            return self.retry(text=instruction, detail="", save_text=self.clean(text=text).strip())

        background_results = []

        if not ctx.has_running_subagents():
            background_results = self.background.drain()

        notice, notifications = self.partition_background(results=background_results, context=ctx)

        if notice or notifications:
            self.save_assistant(text=self.clean(text=text).strip())
            ctx.step_tracker.reset()
            self.next_request(text="", tool_results=(), extras=notice, background_notifications=notifications)
            return True

        if not self.used_tools:
            return self.complete(text=text, explicit=False)

        return self.retry(text=FINISH_REQUIRED_CONTINUATION, detail="finish_required", save_text=self.clean(text=text).strip())

    def complete(self, *, text, explicit=True, already_shown=False):
        """Yield while background work remains or apply final-answer stop hooks"""
        ctx = self.adapter.ctx
        self.final_text = self.clean(text=text).strip()

        if background_work_pending(ctx=ctx):
            if self.final_text and not already_shown:
                self.save_assistant(text=self.final_text, intermediate=True)

            begin_background_wait(ctx=ctx, text=self.final_text)
            return False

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

        if not already_shown:
            self.save_assistant(text=self.final_text)

        if explicit and not already_shown:
            ctx.event_handler.emit(event=StreamLifecycleEvent(kind="completed", model=self.adapter.model or "", index=self.iteration, text=self.final_text))
            ctx.event_handler.emit(event=ModelResponseReceived(text=self.final_text, recorded=True))

        finish_working_round(ctx=ctx)
        return False

    async def execute(self, *, calls):
        """Filter remaining calls by mode and execute one registered tool batch"""
        ctx = self.adapter.ctx
        results = []

        if calls:
            mark_tool_execution()
            results = await self.execute_batch(calls=calls, event_handler=ctx.event_handler, context=ctx)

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

        if not ctx.has_running_subagents() and finish_text(results=results) is None and not any(result.data.get("wait_for_background") for result in results):
            notice, notifications = self.partition_background(results=self.background.drain(), context=ctx)

        if notice:
            extras = f"{extras}\n\n{notice}" if extras else notice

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
            already_shown = not text

            if already_shown:
                text = self.final_text

            if not self.complete(text=text, already_shown=already_shown):
                self.adapter.conversation.record_tool_results(results=self.adapter.canonical_request.tool_results)

                if self.adapter.ctx.waiting_for_background:
                    return LoopStop(reason="waiting_background")

                response.content = self.final_text
                return LoopStop(reason="complete")

        return None

    def finish(self, *, request, outcome) -> TurnResult:
        """Return the recorded continuation policy's final text"""
        if outcome.stop_reason == "waiting_background" or (outcome.stop_reason == "complete" and self.adapter.ctx.waiting_for_background):
            return TurnResult(text="", state=TurnState.WAITING_BACKGROUND)

        return TurnResult(text=self.final_text, state=TurnState.COMPLETED)

    def cancel(self) -> TurnResult:
        """Record an unsaved partial response and close interrupted calls"""
        if not self.adapter.cancelled and self.response is not None:
            text = handle_hard_interrupt(session=self.adapter.session, full_response=self.response.content, model=self.adapter.model, last_usage=self.response.usage_metadata, ctx=self.adapter.ctx)
        else:
            self.adapter.ctx.tool_cancel_scope = None
            self.adapter.conversation.close_pending_calls(reason="interrupted by user")
            finish_working_round(ctx=self.adapter.ctx, force=True)
            self.adapter.ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
            text = "[Interrupted]"

        self.adapter.ctx.interrupted = True
        return TurnResult(text=text, state=TurnState.INTERRUPTED, interrupted=True)

    def append_assistant_only(self, *, response):
        """Leave provider history with the canonical conversation after policy recording"""
        return None
