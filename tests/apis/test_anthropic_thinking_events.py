import asyncio
import json

import httpx
import pytest
from aiohttp import web

from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, ReasoningDelta
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway


class Settings:
    """Supply default settings without persistent state"""

    def get(self, *, key, default=None):
        """Return the requested setting default"""
        return default


@pytest.mark.parametrize("transport", ["ordinary", "httpx", "aiohttp"])
@pytest.mark.parametrize("thinking", ["Check the factors", ""])
def test_anthropic_exposed_thinking_reaches_model_events(monkeypatch, transport, thinking):
    """Deliver exposed reasoning without displaying signatures or redacted content"""
    provider = AnthropicProvider(model="claude-opus-5-5")
    provider._use_aiohttp = transport == "aiohttp"
    events = [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": thinking}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "opaque signature"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Answer"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
        {"type": "message_stop"},
    ]
    body = "".join(f"data: {json.dumps(obj=event)}\n\n" for event in events)

    def handle(request):
        """Return a native response through the selected HTTP mode"""
        payload = json.loads(s=request.content)
        assert payload["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Question"}]}]

        if transport == "ordinary":
            return httpx.Response(status_code=200, json={
                "content": [
                    {"type": "thinking", "thinking": thinking, "signature": "opaque signature"},
                    {"type": "redacted_thinking", "data": "opaque data"},
                    {"type": "text", "text": "Answer"},
                ], "stop_reason": "end_turn",
            })

        return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text=body)

    async def handle_aiohttp(request):
        """Serve native events over the actual aiohttp client transport"""
        payload = await request.json()
        assert payload["stream"] is True
        return web.Response(text=body, content_type="text/event-stream")

    monkeypatch.setattr(provider, "_http_client_kwargs", lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=handle)})
    gateway = ProviderModelGateway(provider_factory=lambda **options: provider, settings=Settings())
    conversation = gateway.open(selection=ModelSelection(provider_id="sample", model_id=provider.model, display_name="Claude"))

    async def run():
        """Capture model events and close the owned local server"""
        runner = None

        if transport == "aiohttp":
            app = web.Application()
            app.router.add_post(path="/v1/messages", handler=handle_aiohttp)
            runner = web.AppRunner(app=app)
            await runner.setup()
            site = web.TCPSite(runner=runner, host="127.0.0.1", port=0)
            await site.start()
            provider._base_url = f"http://127.0.0.1:{runner.addresses[0][1]}"

        try:
            return [event async for event in conversation.events(request=ModelRequest(
                messages=(ModelMessage(role="user", content="Question"),), system_prompt="",
                stream=transport != "ordinary", retry_on_error=False,
            ))]
        finally:
            if runner is not None:
                await runner.cleanup()

    received = asyncio.run(main=run())
    reasoning = [event.text for event in received if isinstance(event, ReasoningDelta)]

    if thinking:
        assert reasoning == [thinking]
    else:
        assert reasoning == []

    assert isinstance(received[-1], Completed)
    assert received[-1].message.content == "Answer"
    assert received[-1].metadata["reasoning_content"] == thinking
