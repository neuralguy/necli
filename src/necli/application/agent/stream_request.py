import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from necli.application.agent.context import AgentContext
from necli.application.agent.loop_kernel import LoopStop, ModelRequestPort, request_stream
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.stream import LiveStream, StreamEarlyAbort
from necli.application.agent.stream_execution import StreamExecutionState
from necli.application.agent.turn import (
    current_agent_turn,
    mark_model_request,
    mark_response_processing,
)
from necli.application.agent.working import finish_working_round
from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.sessions.session import Session
from necli.core.models.agent import AgentMode
from necli.core.models.agent_events import (
    AgentNotice,
    ModelResponseReceived,
    RoundProgressEvent,
    StreamLifecycleEvent,
)
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import (
    Completed,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageUpdate,
)
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.model import ModelConversation


@dataclass
class StreamRequestAdapter(ModelRequestPort):
    """Request one response and preserve the interactive streaming lifecycle"""

    canonical_request: ModelRequest
    conversation: ModelConversation
    model: str
    ctx: AgentContext
    session: Session | None = None
    message_num: int = 1
    on_system_prompt_count: Callable[..., None] | None = None
    on_autoprune: Callable[..., None] | None = None
    on_status_refresh: Callable[[], None] | None = None
    execution_state: StreamExecutionState | None = None
    on_prepare_request: Callable[[], Awaitable[str]] | None = None
    live_model_label: Callable[[], str] | None = None
    cancelled: bool = False

    async def request(self, *, schemas: list[ToolDescriptor], iteration: int) -> AIMessage | LoopStop:
        """Request one normalized model response through the canonical stream"""
        if self.on_prepare_request is not None:
            self.canonical_request = replace(self.canonical_request, system_prompt=await self.on_prepare_request())

        turn = current_agent_turn()
        routing_state = self.canonical_request.routing_state

        if turn is not None:
            routing_state = turn.routing_state

        request = replace(self.canonical_request, tools=tuple(schemas), routing_state=routing_state)
        return await self._request_response(request=request, iteration=iteration)

    async def send(self) -> tuple:
        """Stream one response while retaining the current interactive round contract"""
        schemas = self.ctx.tool_catalog.descriptors(mode=AgentMode(value=self.ctx.mode))

        request = replace(self.canonical_request, tools=tuple(schemas))
        response = await self._request_response(request=request, iteration=self.message_num)
        state = self.execution_state
        return response.content, state.inline_results, state.inline_call_keys, response.usage_metadata, response.tool_calls, response.response_metadata.get("reasoning_content", ""), response.response_metadata.get("finish_reason", ""), bool(response.response_metadata.get("stream_incomplete", False))

    async def _request_response(self, *, request: ModelRequest, iteration: int) -> AIMessage:
        """Retry the same logical request after a live model switch"""
        while True:
            if self.live_model_label is not None:
                self.model = self.live_model_label()

            result = await self._process(request=request, iteration=iteration)

            if result is not None:
                response, self.execution_state = result
                return response

    async def _process(self, *, request: ModelRequest, iteration: int) -> tuple[AIMessage, StreamExecutionState] | None:
        """Process one canonical request through the live stream and return its response and execution state"""
        self.cancelled = False
        mark_model_request()
        stream = LiveStream(
            model=self.model, ctx=self.ctx, message_num=iteration,
        )
        stream.start()
        stats = getattr(self.ctx, "_turn_stats", None)
        round_start = time.monotonic()

        if stats is not None:
            stats.start_round()

        usage = {}
        reasoning = ""
        finish_reason = None
        metadata = {}
        native_calls = ()
        api_sys = ""

        async def on_event(*, event):
            """Project one model event into the live response"""
            nonlocal usage, reasoning, finish_reason, metadata

            if isinstance(event, TextDelta):
                await stream.on_text_update(event.text)

            elif isinstance(event, ReasoningDelta):
                stream.on_reasoning_update(event.text)
                reasoning = event.text

            elif isinstance(event, ToolCallDelta):
                stream.on_native_tool_update(chunks=[{"index": event.index, "id": event.id, "name": event.name, "args": event.args_chunk, "reset": event.reset, "confirmed": event.confirmed}])

            elif isinstance(event, UsageUpdate):
                usage = {"input_tokens": event.usage.input_tokens, "output_tokens": event.usage.output_tokens, "cache_read_tokens": event.usage.cache_read_tokens}

            elif isinstance(event, Completed):
                metadata = dict(event.metadata)
                finish_reason = event.stop_reason or ""
                usage = dict(metadata.get("usage") or {}) | usage | {"input_tokens": event.usage.input_tokens, "output_tokens": event.usage.output_tokens, "cache_read_tokens": event.usage.cache_read_tokens}
                reasoning = metadata.get("reasoning_content") or reasoning

        try:
            api_sys = request.system_prompt
            self.ctx.diagnostics.record(level="INFO", event_name="api.request.start", message="Model request started", values={"model": self.model, "tools": len(request.tools)})
            request = replace(request, event_sink=self.ctx.event_handler)

            if self.live_model_label is None:
                outcome = await request_stream(conversation=self.conversation, request=request, on_event=on_event)
            else:
                session = self.conversation.session
                history = list(session.messages)
                task = asyncio.create_task(coro=request_stream(conversation=self.conversation, request=request, on_event=on_event))
                restart_requested = False

                def restart() -> None:
                    """Cancel the unfinished provider response without cancelling live tools"""
                    nonlocal restart_requested

                    if not restart_requested and finish_reason is None and not task.done():
                        restart_requested = True
                        task.cancel()

                self.ctx.restart_model_request = restart

                try:
                    await asyncio.wait(fs=(task,))
                finally:
                    self.ctx.restart_model_request = None

                    if not task.done():
                        if not restart_requested:
                            task.cancel()

                        await asyncio.gather(task, return_exceptions=True)

                if restart_requested and task.cancelled():
                    await stream.drain_pending_executions()

                    if not stream.inline_calls:
                        session.messages[:] = history
                        self.ctx.event_handler.emit(event=StreamLifecycleEvent(kind="restarted", model=self.model, index=iteration))
                        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="retry_cleared"))

                        if stats is not None:
                            stats.end_round(round_time=time.monotonic() - round_start)

                        return None

                    if len(session.messages) > len(history) and isinstance(session.messages[-1], AIMessage):
                        session.messages.pop()

                    response = stream.buffer
                    native_calls = [{"id": call.id, "name": call.tool_name, "args": call.args} for call in stream.inline_calls]
                    session.add_assistant(content=sanitize_response(response), tool_calls=native_calls, reasoning_content=reasoning)
                    outcome = None
                else:
                    outcome = task.result()

            if outcome is not None:
                if outcome.response is None:
                    if outcome.stop is not None and outcome.stop.error is not None:
                        raise outcome.stop.error

                    raise RuntimeError("Model response stream ended without a completed response")

                response = outcome.response.content
                native_calls = outcome.response.tool_calls
                usage = usage or outcome.response.usage_metadata
                metadata = dict(outcome.response.response_metadata) | metadata

            metadata["text"] = response
            metadata["finish_reason"] = finish_reason
            metadata["reasoning_content"] = reasoning
            self.ctx.event_handler.emit(event=RoundProgressEvent(kind="retry_cleared"))

            if self.on_system_prompt_count is not None:
                self.on_system_prompt_count(api_sys=api_sys)

            if self.on_autoprune is not None:
                self.on_autoprune(api_result=metadata)

            if usage:
                input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
                duration = time.monotonic() - stream.start_time
                ttfb = stream._ttfb or 0.0

                if stats is not None:
                    stats.add_api_call(duration=duration, ttfb=ttfb, input_tokens=input_tokens, output_tokens=output_tokens)

                self.ctx.diagnostics.record(level="INFO", event_name="api.request.end", message="Model request completed", values={"duration": duration, "ttfb": ttfb, "input_tokens": input_tokens, "output_tokens": output_tokens, "tool_calls": len(native_calls), "finish_reason": finish_reason})

            await stream.on_text_complete(text=response)
            self.ctx.event_handler.emit(event=ModelResponseReceived(
                text=response, usage=usage or None, reasoning=reasoning, calls=tuple(native_calls),
                incomplete=bool(metadata.get("stream_incomplete")),
            ))
            await stream.drain_pending_executions()
            stream.stop(show_final=True)

        except asyncio.CancelledError:
            self.cancelled = True
            self.ctx.event_handler.emit(event=AgentNotice(code="agent.interrupted", parameters={}))
            await stream.cancel_and_drain_pending_executions()
            stream.stop(cancelled=True)
            partial = stream.buffer.strip()
            self.ctx.event_handler.emit(event=ModelResponseReceived(text=partial, usage=usage or None, reasoning=reasoning, cancelled=True))

            if partial and self.session is not None:
                self.session.add_assistant_message(content=partial, model=self.model or "", usage=usage or None)
                self.session.add_runtime_event(
                    content=format_runtime_event("response_interrupted", "Interrupted by user"),
                    model=self.model or "",
                )

            finish_working_round(ctx=self.ctx)
            raise

        except StreamEarlyAbort:
            self.ctx.diagnostics.record(level="INFO", event_name="api.stream.aborted", message="Stream aborted early", values={})
            await stream.cancel_and_drain_pending_executions()
            stream.stop(show_final=True)
            response = stream.buffer
            self.ctx.event_handler.emit(event=ModelResponseReceived(text=response, usage=usage or None, reasoning=reasoning))

        except Exception as exception:
            self.ctx.diagnostics.record(level="ERROR", event_name="api.request.error", message=str(exception), values={"duration": time.monotonic() - stream.start_time})
            await stream.cancel_and_drain_pending_executions()
            stream.stop(cancelled=True)

            finish_working_round(ctx=self.ctx)
            raise

        mark_response_processing()
        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="usage", index=iteration, usage=usage or None))
        visible_names = []

        for call in native_calls:
            if not isinstance(call, dict):
                continue

            name = str(call.get("name") or "")
            descriptor = self.ctx.tool_catalog.get(name=name)

            if descriptor is None or descriptor.category != "control":
                visible_names.append(name)

        self.ctx.event_handler.emit(event=RoundProgressEvent(kind="calls", index=iteration, names=tuple(visible_names)))

        if self.on_status_refresh is not None:
            self.on_status_refresh()

        if stats is not None:
            stats.end_round(round_time=time.monotonic() - round_start)

        state = StreamExecutionState(inline_results=stream.inline_results, inline_call_keys=stream.inline_call_keys, inline_calls=stream.inline_calls)
        return AIMessage(content=sanitize_response(response), tool_calls=native_calls, usage_metadata=usage, response_metadata=metadata), state
