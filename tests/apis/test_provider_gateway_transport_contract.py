import asyncio
from copy import deepcopy

import pytest

from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import AIMessage
from necli.core.models.providers import ModelCapabilities
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway


class Settings:
    """Supply explicit generation configuration"""

    def get(self, *, key, default=None):
        """Return explicit defaults for this test runtime"""
        return {"temperature": 0.4}.get(key, default)


class Provider(BaseProvider):
    """Capture native requests without network access"""

    streaming = False
    model_capabilities = ModelCapabilities()

    def __init__(self):
        """Initialize captured invocation records"""
        super().__init__(streaming=False)
        self.calls = []
        self.usage = []

    async def ainvoke(self, *, messages, **options):
        """Return one normalized native response"""
        self.calls.append((messages, options))
        return AIMessage(content="answer", usage_metadata={"input_tokens": 3, "output_tokens": 2})

    def spend_usage(self, *, usage):
        """Capture billed usage for this provider owner"""
        self.usage.append(usage)


def test_gateway_invocation_normalizes_messages_and_tools_without_mutating_schema():
    """Check normalized invocation and immutable canonical input"""
    provider = Provider()
    constructed = []

    def factory(**options):
        """Capture explicit provider construction"""
        constructed.append(options)
        return provider

    gateway = ProviderModelGateway(provider_factory=factory, settings=Settings())
    assert constructed == []
    conversation = gateway.open(
        selection=ModelSelection(provider_id="sample", model_id="model", display_name="Model")
    )
    schema = {
        "type": "function",
        "function": {
            "name": "read",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": [],
            },
        },
    }
    original = deepcopy(x=schema)
    request = ModelRequest(
        messages=(ModelMessage(role="user", content="hello"),),
        system_prompt="system",
        stream=False,
        metadata={"provider_tools": [schema]},
    )
    completed = asyncio.run(conversation.invoke(request=request))
    assert isinstance(completed, Completed)
    assert completed.message.content == "answer"
    assert completed.usage.input_tokens == 3
    assert constructed == [{"provider_id": "sample", "model_id": "model", "temperature": 0.4}]
    assert schema == original
    assert provider.calls[0][1]["tools"][0]["function"]["strict"]
    assert provider.calls[0][1]["tools"][0]["function"]["parameters"]["required"] == ["path"]
    assert [message.content for message in provider.calls[0][0]] == ["system", "hello"]
    assert provider.usage


def test_gateway_invocation_cancellation_cancels_provider_request():
    """Check producer cancellation reaches the native transport"""
    stopped = []

    async def scenario():
        """Cancel the event consumer while invocation remains active"""
        started = asyncio.Event()

        class WaitingProvider(Provider):
            """Wait until the native request is cancelled"""

            async def ainvoke(self, *, messages, **options):
                """Record native cleanup on cancellation"""
                try:
                    started.set()
                    await asyncio.Future()
                finally:
                    stopped.append(True)

        gateway = ProviderModelGateway(
            provider_factory=lambda **options: WaitingProvider(), settings=Settings()
        )
        conversation = gateway.open(
            selection=ModelSelection(provider_id="sample", model_id="model", display_name="Model")
        )
        task = asyncio.create_task(
            coro=conversation.invoke(
                request=ModelRequest(messages=(), system_prompt="", stream=False)
            )
        )
        await started.wait()
        task.cancel()

        with pytest.raises(expected_exception=asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert stopped == [True]
