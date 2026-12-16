from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, nullcontext
from dataclasses import dataclass
from typing import Any

from necli.application.model_request_scope import network_timeout
from necli.core.model_mapper import content_to_text, map_model_message, map_token_usage
from necli.core.models.agent import ModelSelection
from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from necli.core.models.providers import ModelCapabilities
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import (
    Completed,
    Failed,
    ModelEvent,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageUpdate,
)
from necli.core.ports.events import EventSink
from necli.core.ports.model import ModelConversation
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.providers._retry import stream_with_throttle_retry, with_throttle_retry
from necli.infrastructure.providers.base import BaseProvider, _RetryableStreamError
from necli.infrastructure.providers.router_provider import RouterProvider


def _provider_defaults(*, settings: SettingsPort) -> dict[str, Any]:
    """Read configured generation defaults used when constructing providers"""
    options: dict[str, Any] = {}
    temperature = settings.get(key="temperature")

    if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
        options["temperature"] = float(temperature)

    max_tokens = settings.get(key="max_tokens", default=0)

    if isinstance(max_tokens, (int, float)) and int(max_tokens) > 0:
        options["max_tokens"] = int(max_tokens)

    effort = settings.get(key="reasoning_effort", default="")

    if isinstance(effort, str) and effort:
        options["reasoning_effort"] = effort

    if settings.get(key="pro", default=False):
        options["pro"] = True

    if settings.get(key="fast", default=False):
        options["fast"] = True

    if settings.get(key="thinking", default=False):
        options["thinking"] = True

    return options


def _native_messages(messages: tuple[ModelMessage, ...]) -> list:
    """Convert neutral model messages into provider message objects"""
    native = []

    for message in messages:
        if message.role == "user":
            native.append(HumanMessage(content=message.content))
        elif message.role == "assistant":
            native.append(AIMessage(content=message.content, tool_calls=[{"id": call.id, "name": call.tool_name, "args": call.args} for call in message.tool_calls]))
        elif message.role == "system":
            native.append(SystemMessage(content=message.content))
        elif message.role == "tool":
            native.append(ToolMessage(content=message.content, tool_call_id=message.tool_call_id, name=message.name))
        else:
            raise ValueError(f"Unsupported model message role: {message.role}")

    return native


def _provider_usage(value: object) -> dict[str, int]:
    """Normalize usage metadata attached to provider message objects"""
    usage = {}

    if isinstance(value, dict):
        usage = value

    if not usage:
        return {}

    result: dict[str, int] = {}
    input_tokens = usage.get("input_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    cache_read = usage.get("cache_read_input_tokens", 0)
    cache_creation = usage.get("cache_creation_input_tokens", 0)
    reasoning = (usage.get("output_token_details") or {}).get("reasoning", 0)

    if input_tokens:
        result["input"] = int(input_tokens)

    if output_tokens:
        result["output"] = int(output_tokens)

    if cache_read:
        result["cache_read"] = int(cache_read)

    if cache_creation:
        result["cache_creation"] = int(cache_creation)

    if reasoning:
        result["reasoning"] = int(reasoning)

    total = usage.get("total_tokens", 0)

    if total:
        result["total"] = int(total)
    elif input_tokens or output_tokens:
        result["total"] = int(input_tokens or 0) + int(output_tokens or 0)

    return result


def _response_usage(response: object) -> dict[str, int]:
    """Normalize usage from either provider response metadata convention"""
    usage = getattr(response, "usage_metadata", None) or {}

    if usage:
        normalized = _provider_usage(value=usage)

        if normalized:
            return normalized

    metadata = getattr(response, "response_metadata", None) or {}
    values = metadata.get("token_usage") or metadata.get("usage") or {}

    if not isinstance(values, dict):
        return {}

    input_tokens = values.get("prompt_tokens", values.get("input_tokens", 0)) or 0
    output_tokens = values.get("completion_tokens", values.get("output_tokens", 0)) or 0
    prompt_details = values.get("prompt_tokens_details") or values.get("input_tokens_details") or {}
    cache_read = 0

    if isinstance(prompt_details, dict):
        cache_read = prompt_details.get("cached_tokens", prompt_details.get("cache_read_tokens", 0))

    output_details = values.get("completion_tokens_details") or values.get("output_tokens_details") or {}
    reasoning = output_details.get("reasoning_tokens", output_details.get("reasoning", 0))
    result = {}

    if input_tokens or output_tokens:
        result = {"input": int(input_tokens), "output": int(output_tokens), "total": int(values.get("total_tokens") or input_tokens + output_tokens)}

    if cache_read:
        result["cache_read"] = int(cache_read)

    if reasoning:
        result["reasoning"] = int(reasoning)

    return result


@dataclass(slots=True)
class ProviderModelConversation:
    """Send model requests directly to an explicitly supplied provider instance"""

    selection: ModelSelection
    _provider: BaseProvider
    settings: SettingsPort
    event_sink: EventSink | None = None

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return immutable model capabilities from the provider"""
        return self._provider.model_capabilities

    @property
    def session(self) -> object:
        """Report that stateless transport owns no application session"""
        return None

    def activate(self):
        """Return the stateless conversation context manager"""
        return nullcontext(enter_result=self)

    def reset(self) -> None:
        """Reset conversation-local provider state"""
        return None

    def close_pending_calls(self, reason: str) -> int:
        """Report that transport does not retain pending native calls"""
        return 0

    def record_tool_results(self, *, results: tuple[dict, ...]) -> None:
        """Accept terminal results without retaining stateless transport history"""
        return None

    async def close(self) -> None:
        """Close the stateless conversation"""
        return None

    async def events(self, *, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Invoke the provider and yield normalized cumulative model events"""
        queue: asyncio.Queue[object] = asyncio.Queue()
        finished = object()
        sink = self.event_sink

        if request.event_sink is not None:
            sink = request.event_sink

        messages = _native_messages(messages=request.messages)

        if request.native_messages:
            messages = list(request.native_messages)

        options = _provider_defaults(settings=self.settings)

        for mode in ("pro", "fast"):
            options.setdefault(mode, False)

        options.update(request.generation_options)
        parameters = {name: getattr(request.parameters, name) for name in ("temperature", "max_tokens", "top_p") if getattr(request.parameters, name) is not None}
        options.update(parameters)

        if isinstance(self._provider, RouterProvider):
            routing_state = request.routing_state

            if routing_state is None:
                routing_state = {}

            options["routing_state"] = routing_state

        tools = list(request.metadata.get("provider_tools", ()))

        if tools:
            options.update(tools=tools, tool_choice="auto")

        if request.system_prompt and not request.native_messages:
            messages.insert(0, SystemMessage(content=request.system_prompt))

        displayed_route = ("", "")

        def publish_model() -> None:
            """Publish a changed request model and routed account before visible output"""
            nonlocal displayed_route

            if not request.report_round_model or sink is None:
                return

            model = self._provider.selected_model
            router_id = ""
            provider_id = ""

            if isinstance(self._provider, RouterProvider):
                router_id = self._provider.router_id
                provider_id = self._provider.selected_provider_id

            if (model, provider_id) != displayed_route:
                displayed_route = (model, provider_id)
                sink.emit(event=RoundProgressEvent(kind="model", model=model, router_id=router_id, provider_id=provider_id))

        closing = False

        async def on_text(value: str) -> None:
            """Publish a cumulative text update and await its consumption"""
            publish_model()
            consumed = asyncio.get_running_loop().create_future()
            queue.put_nowait((TextDelta(text=value), consumed))

            if not closing:
                await consumed

        def on_reasoning(value: str) -> None:
            """Publish a cumulative reasoning update"""
            publish_model()
            queue.put_nowait(ReasoningDelta(text=value))

        def on_tools(value: list) -> None:
            """Publish provider tool-call fragments"""
            publish_model()

            for tool in value:
                queue.put_nowait(ToolCallDelta(index=tool.get("index", 0), id=tool.get("id") or "", name=tool.get("name") or "", args_chunk=tool.get("args") or "", reset=tool.get("reset", False), confirmed=tool.get("confirmed", False)))

        def on_retry_attempt(attempt: int, total: int, exc: Exception) -> None:
            """Rotate exhausted credentials before the next visible request attempt"""
            if isinstance(exc, _RetryableStreamError) and exc.status_code in self._provider._CREDENTIAL_ROTATE_STATUS_CODES:
                self._provider._rotate_api_credential(reason=f"HTTP {exc.status_code} retry {attempt}/{total}")

        async def produce() -> None:
            """Execute the provider request and publish its result"""
            try:
                self._provider.refresh_credentials()
                self._provider._reset_api_credential_index()

                if request.stream and self._provider.streaming:
                    result = await stream_with_throttle_retry(
                        astream_factory=lambda: self._provider.astream(messages=messages, **options),
                        on_chunk=on_text,
                        on_tool_chunk=on_tools,
                        on_reasoning_chunk=on_reasoning,
                        event_sink=sink,
                        on_retry_attempt=on_retry_attempt,
                        idle_timeout=network_timeout(seconds=float(self.settings.get(key="stream_idle_timeout", default=180))),
                        retry_on_error=request.retry_on_error,
                        throttle_text=request.throttle_text,
                    )
                else:
                    result = await with_throttle_retry(coro_factory=lambda: self._provider.ainvoke(messages=messages, **options), event_sink=sink, on_retry_attempt=on_retry_attempt, retry_on_error=request.retry_on_error)

                publish_model()
                usage_info = _response_usage(response=result)

                if usage_info.get("cache_read") or usage_info.get("cache_creation"):
                    creation_factor, read_factor = self._provider.cache_cost_factors
                    usage_info["cache_creation_factor"] = float(creation_factor)
                    usage_info["cache_read_factor"] = float(read_factor)

                if usage_info and request.bill_usage:
                    self._provider.spend_usage(usage=usage_info)

                raw_text = content_to_text(content=result.content)
                calls = []

                for call in result.tool_calls:
                    native_call = dict(call)
                    native_call["id"] = call.get("id") or f"call_{uuid.uuid4().hex[:16]}"
                    calls.append(native_call)
                response_metadata = result.response_metadata
                reasoning = result.additional_kwargs.get("reasoning_content") or response_metadata.get("reasoning_content") or ""

                if not request.stream or not self._provider.streaming:
                    if reasoning:
                        on_reasoning(value=reasoning)

                    if raw_text:
                        await on_text(value=raw_text)

                usage = map_token_usage(value=usage_info)
                queue.put_nowait(UsageUpdate(usage=usage))
                metadata = {"text": raw_text, "raw_text": raw_text, "tool_calls": calls, "reasoning_content": reasoning, "usage": usage_info, "finish_reason": response_metadata.get("finish_reason"), "stream_incomplete": bool(response_metadata.get("stream_incomplete", False))}
                metadata["usage_metadata"] = dict(result.usage_metadata)
                queue.put_nowait(Completed(message=map_model_message(result=metadata), stop_reason=metadata["finish_reason"] or "", usage=usage, metadata=metadata))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                queue.put_nowait(Failed(error=error))
            finally:
                queue.put_nowait(finished)

        producer = asyncio.create_task(coro=produce())

        try:
            while True:
                event = await queue.get()

                if event is finished:
                    break

                if isinstance(event, tuple):
                    update, consumed = event
                    yield update
                    consumed.set_result(None)
                else:
                    yield event

            await producer
        finally:
            closing = True

            if not producer.done():
                producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)

    async def invoke(self, *, request: ModelRequest) -> ModelEvent:
        """Consume model events until a terminal event is received"""
        async with aclosing(thing=self.events(request=request)) as events:
            async for event in events:
                if isinstance(event, (Completed, Failed)):
                    return event

        raise RuntimeError("Model conversation ended without a terminal event")


@dataclass(slots=True)
class ProviderModelGateway:
    """Open provider transport conversations through the injected provider factory"""

    provider_factory: Callable[..., BaseProvider]
    settings: SettingsPort
    event_sink: EventSink | None = None

    def open(self, *, selection: ModelSelection) -> ModelConversation:
        """Open a stateless conversation for a selected provider model"""
        provider = self.provider_factory(provider_id=selection.provider_id, model_id=selection.model_id, **_provider_defaults(settings=self.settings))
        return ProviderModelConversation(selection=selection, _provider=provider, settings=self.settings, event_sink=self.event_sink)

    async def close(self) -> None:
        """Close gateway resources"""
        return None
