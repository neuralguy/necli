from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessageChunk
from necli.core.models.providers import ModelCapabilities
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, ReasoningDelta, TextDelta
from necli.infrastructure.providers import model_gateway


class FakeProvider:
    """Provide deterministic asynchronous model responses"""

    streaming = True
    selected_model = "model"
    model_capabilities = ModelCapabilities()

    def __init__(self):
        """Initialize provider observations"""
        self.calls = []
        self.billed = []
        self.stopped = []

    async def astream(self, messages, **options):
        """Yield cumulative-compatible response chunks"""
        self.calls.append((messages, options))

        try:
            yield AIMessageChunk(content="Hello")
            yield AIMessageChunk(
                content=" world",
                additional_kwargs={"reasoning_content": "thinking"},
                response_metadata={"finish_reason": "stop"},
                usage_metadata={"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
            )
        finally:
            self.stopped.append(True)

    async def ainvoke(self, messages, **options):
        """Return one non-streaming response"""
        self.calls.append((messages, options))
        return AIMessageChunk(
            content="answer", additional_kwargs={"reasoning_content": "thinking"},
            usage_metadata={"input_tokens": 5, "output_tokens": 3},
        )

    def spend_usage(self, usage):
        """Record usage submitted for billing"""
        self.billed.append(usage)

    def refresh_credentials(self):
        """Provide the credential refresh hook expected by production transport"""

    def _reset_api_credential_index(self):
        """Provide the credential reset hook expected by production transport"""

    @property
    def _CREDENTIAL_ROTATE_STATUS_CODES(self):
        """Match the provider contract used to classify retry status codes"""
        return (402, 429)

    @property
    def cache_cost_factors(self):
        """Return provider prompt-cache usage cost factors"""
        return (1.0, 1.0)


def _conversation(*, provider):
    """Create a gateway conversation backed by an explicit provider factory"""
    gateway = model_gateway.ProviderModelGateway(
        provider_factory=lambda **kwargs: provider,
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
    )
    return gateway.open(selection=ModelSelection(provider_id="sample", model_id="model"))


def test_provider_transport_streams_cumulative_events_and_metadata():
    """Assert streaming callbacks, terminal metadata, and provider billing"""
    provider = FakeProvider()
    conversation = _conversation(provider=provider)
    events = asyncio.run(
        _collect(
            conversation=conversation, request=ModelRequest(messages=(), system_prompt="system")
        )
    )

    assert [event.text for event in events if isinstance(event, TextDelta)] == [
        "Hello",
        "Hello world",
    ]
    assert any(isinstance(event, ReasoningDelta) and event.text == "thinking" for event in events)
    completed = events[-1]
    assert isinstance(completed, Completed)
    assert completed.metadata["text"] == "Hello world"
    assert completed.metadata["raw_text"] == "Hello world"
    assert completed.metadata["finish_reason"] == "stop"
    assert completed.usage.input_tokens == 4
    assert provider.billed == [{"input": 4, "output": 2, "total": 6}]
    assert provider.calls[0][0][0].content == "system"


def test_provider_transport_non_streaming_and_billing_toggle():
    """Assert non-streaming request mode and disabled billing"""
    provider = FakeProvider()
    conversation = _conversation(provider=provider)
    request = ModelRequest(messages=(), system_prompt="", stream=False, bill_usage=False)
    events = asyncio.run(_collect(conversation=conversation, request=request))

    assert [event for event in events if isinstance(event, (ReasoningDelta, TextDelta))] == [
        ReasoningDelta(text="thinking"), TextDelta(text="answer"),
    ]
    assert isinstance(events[-1], Completed)
    assert provider.calls[0][1] == {"pro": False, "fast": False}
    assert provider.billed == []


async def test_generation_modes_can_be_disabled_on_an_open_conversation():
    """Apply both live preferences per request rather than keeping provider defaults"""
    values = {"pro": True, "fast": False}
    provider = FakeProvider()
    gateway = model_gateway.ProviderModelGateway(
        provider_factory=lambda **kwargs: provider,
        settings=SimpleNamespace(get=lambda *, key, default=None: values.get(key, default)),
    )
    conversation = gateway.open(selection=ModelSelection(provider_id="sample", model_id="model"))
    request = ModelRequest(messages=(), system_prompt="", stream=False)

    await _collect(conversation=conversation, request=request)
    values.update(pro=False, fast=True)
    await _collect(conversation=conversation, request=request)
    values.update(fast=False)
    await _collect(conversation=conversation, request=request)

    assert [options for _, options in provider.calls] == [
        {"pro": True, "fast": False}, {"pro": False, "fast": True}, {"pro": False, "fast": False},
    ]


def test_provider_transport_cancels_producer_on_consumer_close():
    """Assert closing the event consumer cancels its live provider stream"""
    provider = FakeProvider()
    conversation = _conversation(provider=provider)

    async def scenario():
        """Close the event iterator after the first text event"""
        stream = conversation.events(request=ModelRequest(messages=(), system_prompt=""))
        event = await anext(stream)
        await stream.aclose()
        return event

    event = asyncio.run(scenario())

    assert isinstance(event, TextDelta)
    assert provider.stopped == [True]


def test_cancellation_finishes_with_throttled_text_still_buffered():
    """Close the producer without awaiting delivery to a cancelled consumer"""

    async def scenario():
        """Cancel after a second chunk is buffered but not published"""
        buffered = asyncio.Event()

        class BufferedProvider(FakeProvider):
            """Retain a throttled text fragment until cancellation"""

            async def astream(self, messages, **options):
                """Publish two adjacent fragments and keep the connection open"""
                self.calls.append((messages, options))

                try:
                    yield AIMessageChunk(content="first")
                    yield AIMessageChunk(content=" buffered")
                    buffered.set()
                    await asyncio.Event().wait()
                finally:
                    self.stopped.append(True)

        provider = BufferedProvider()
        conversation = _conversation(provider=provider)
        task = asyncio.create_task(coro=_collect(
            conversation=conversation, request=ModelRequest(messages=(), system_prompt=""),
        ))
        await asyncio.wait_for(fut=buffered.wait(), timeout=2)
        task.cancel()
        done, _ = await asyncio.wait(fs={task}, timeout=2)

        try:
            assert task in done
            assert task.cancelled()
            assert provider.stopped == [True]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


async def _collect(*, conversation, request):
    """Collect all model events from one request"""
    return [event async for event in conversation.events(request=request)]
