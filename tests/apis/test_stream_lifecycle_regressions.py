import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from necli.application.model_access import ApplicationModelAccess
from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessageChunk
from necli.infrastructure.providers import _retry
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.chatgpt import transport
from necli.infrastructure.providers.chatgpt.transport import ChatGPTProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway


class ResponseStream(httpx.AsyncByteStream):
    """Track HTTP response closure before event-loop shutdown"""

    def __init__(self, *, data):
        """Store one SSE response and its cleanup observations"""
        self.data = data
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        """Yield one response fragment and wait for cancellation"""
        yield self.data
        self.waiting.set()
        await asyncio.Future()

    async def aclose(self):
        """Record synchronous ownership cleanup"""
        self.closed = True


@pytest.mark.parametrize("provider_type", [BaseProvider, ChatGPTProvider])
@pytest.mark.parametrize("interrupt", ["none", "callback", "waiting"])
def test_auxiliary_request_closes_http_stream(monkeypatch, provider_type, interrupt):
    """Exercise auxiliary access through the gateway and real HTTP parsing"""
    if provider_type is ChatGPTProvider:
        data = b'data: {"type":"response.output_text.delta","delta":"hello"}\n\n'
        terminal = b'data: {"type":"response.completed","response":{}}\n\n'
    else:
        data = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
        terminal = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

    if interrupt == "none":
        data += terminal

    monkeypatch.setattr(transport, "schedule_chatgpt_usage_refresh", lambda **kwargs: None)
    response_stream = ResponseStream(data=data)

    def respond(request):
        """Return an SSE response without external network access"""
        return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, stream=response_stream)

    provider = provider_type(model="model", streaming=True)
    provider._api_url = "https://example.invalid"
    monkeypatch.setattr(provider, "_http_client_kwargs", lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=respond)})

    if provider_type is ChatGPTProvider:
        async def headers(*, force_refresh):
            """Supply headers without accessing stored credentials"""
            return {}

        monkeypatch.setattr(provider, "_headers", headers)
        monkeypatch.setattr(provider, "_client_kwargs", lambda params: {"transport": httpx.MockTransport(handler=respond)})

    access = ApplicationModelAccess(
        schema_provider=lambda **kwargs: [],
        gateway=ProviderModelGateway(
            provider_factory=lambda **kwargs: provider,
            settings=SimpleNamespace(get=lambda *, key, default=None: default),
        ),
    )

    def on_chunk(text):
        """Interrupt delivery while the provider is suspended at a yield"""
        assert text == "hello"

        if interrupt == "callback":
            raise asyncio.CancelledError()

    async def scenario():
        """Assert cleanup before asyncio.run finalizes abandoned generators"""
        request = access.request(
            selection=ModelSelection(provider_id="sample", model_id="model"),
            messages=[], tools=[], on_chunk=on_chunk,
        )

        if interrupt == "waiting":
            task = asyncio.create_task(coro=request)
            await asyncio.wait_for(fut=response_stream.waiting.wait(), timeout=2)
            task.cancel()

            with pytest.raises(expected_exception=asyncio.CancelledError):
                await task
        elif interrupt == "callback":
            with pytest.raises(expected_exception=asyncio.CancelledError):
                await request
        else:
            response = await request
            assert response.content == "hello"

        assert response_stream.closed

    asyncio.run(main=scenario())


@pytest.mark.parametrize("mark", ["PASS", "FAIL"])
@pytest.mark.parametrize("trailing_usage", [False, True])
def test_finish_reason_completes_stream_without_eof(monkeypatch, mark, trailing_usage):
    """Complete and close a verdict stream after its finish reason while preserving trailing usage"""
    verdict = f"CHECKED\nread succeeded\nGOAL\n[1.1] works - {mark}\nOUTSTANDING\nnone"
    data = f'data: {json.dumps(obj={"choices": [{"delta": {"content": verdict}, "finish_reason": "stop"}]})}\n\n'.encode()

    if trailing_usage:
        data += b'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7}}\n\n'

    response_stream = ResponseStream(data=data)
    provider = BaseProvider(model="model", streaming=True)
    provider._api_url = "https://example.invalid"
    monkeypatch.setattr(target=provider, name="_http_client_kwargs", value=lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=lambda request: httpx.Response(status_code=200, stream=response_stream))})
    access = ApplicationModelAccess(
        schema_provider=lambda **kwargs: [],
        gateway=ProviderModelGateway(
            provider_factory=lambda **kwargs: provider,
            settings=SimpleNamespace(get=lambda *, key, default=None: default),
        ),
    )
    chunks = []

    async def scenario():
        """Observe response completion and HTTP cleanup before event-loop shutdown"""
        response = await asyncio.wait_for(
            fut=access.request(selection=ModelSelection(provider_id="sample", model_id="model"), messages=[], tools=[], on_chunk=chunks.append),
            timeout=2,
        )
        assert response.content == verdict
        assert response.response_metadata["finish_reason"] == "stop"
        assert chunks == [verdict]
        assert response_stream.closed

        if trailing_usage:
            assert response.usage_metadata["input_tokens"] == 11
            assert response.usage_metadata["output_tokens"] == 7

    asyncio.run(main=scenario())


def test_closing_provider_stream_closes_websocket():
    """Close both the WebSocket iterator and connection on interrupted delivery"""
    class WebSocket:
        """Track the iterator and connection lifecycle"""

        def __init__(self):
            """Initialize independent cleanup observations"""
            self.stream_closed = False
            self.closed = False

        async def stream(self, *, payload):
            """Yield partial output with an active request"""
            try:
                yield {"type": "response.output_text.delta", "delta": "hello"}
                await asyncio.Future()
            finally:
                self.stream_closed = True

        async def close(self):
            """Record connection closure"""
            self.closed = True

    websocket = WebSocket()
    provider = ChatGPTProvider(model="model", streaming=True)
    provider._websocket_enabled = True
    provider._websocket = websocket

    async def scenario():
        """Close the public provider stream while all nested iterators are suspended"""
        stream = provider.astream(messages=[])
        chunk = await anext(stream)
        assert chunk.content == "hello"
        await stream.aclose()
        assert websocket.stream_closed
        assert websocket.closed
        assert provider._websocket is None

    asyncio.run(main=scenario())


@pytest.mark.parametrize("websocket", [False, True])
@pytest.mark.parametrize(
    "event_type,index_key",
    [
        ("response.reasoning_summary_text.delta", "summary_index"),
        ("response.reasoning_text.delta", "content_index"),
    ],
)
def test_chatgpt_stream_separates_reasoning_parts(monkeypatch, websocket, event_type, index_key):
    """Deliver space-separated thoughts without changing words or existing whitespace"""
    events = [
        {"type": event_type, "item_id": item, "output_index": output, index_key: part, "delta": delta}
        for item, output, part, delta in [
            ("first", 0, 0, "Patch"),
            ("first", 0, 1, ""),
            ("first", 0, 0, "ing extraction logic"),
            ("first", 0, 1, "Preparing patch decoder "),
            ("first", 0, 2, "Improving partial escape decoding"),
            ("second", 1, 2, "Handling partial escape cleanup"),
            ("second", 1, 3, " Refining patch"),
        ]
    ]
    events.append({"type": "response.completed", "response": {}})
    monkeypatch.setattr(target=transport, name="schedule_chatgpt_usage_refresh", value=lambda **kwargs: None)
    provider = ChatGPTProvider(model="model", streaming=True)

    if websocket:
        async def stream(*, payload):
            """Deliver decoded WebSocket events"""
            for event in events:
                yield event

        provider._websocket_enabled = True
        provider._websocket = SimpleNamespace(stream=stream)
    else:
        async def headers(*, force_refresh):
            """Supply headers without accessing stored credentials"""
            return {}

        def respond(request):
            """Deliver the same events over SSE"""
            return httpx.Response(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                text="".join(f"data: {json.dumps(obj=event)}\n\n" for event in events),
            )

        monkeypatch.setattr(target=provider, name="_headers", value=headers)
        monkeypatch.setattr(
            target=provider, name="_client_kwargs",
            value=lambda params: {"transport": httpx.MockTransport(handler=respond)},
        )

    async def scenario():
        """Assert the emitted deltas already contain their separators before completion"""
        chunks = [chunk async for chunk in provider.astream(messages=[])]
        assert [chunk.additional_kwargs["reasoning_content"] for chunk in chunks[:-1]] == [
            "Patch",
            "ing extraction logic",
            " Preparing patch decoder ",
            "Improving partial escape decoding",
            " Handling partial escape cleanup",
            " Refining patch",
        ]
        assert chunks[-1].response_metadata["stream_complete"] is True

    asyncio.run(main=scenario())


def test_retry_closes_stream_after_callback_failure_with_confirmed_tool_call():
    """Close a suspended provider when callback processing fails after confirmation"""
    closed = []

    async def stream():
        """Yield a confirmed tool call followed by text"""
        try:
            yield AIMessageChunk(tool_call_chunks=[{"index": 0, "id": "call", "name": "read", "args": "{}", "confirmed": True}])
            yield AIMessageChunk(content="hello")
        finally:
            closed.append(True)

    def on_chunk(text):
        """Fail after the retry layer has released a confirmed call"""
        raise RuntimeError("delivery failed")

    async def scenario():
        """Check cleanup before asynchronous-generator finalization"""
        result = await _retry.stream_with_throttle_retry(
            astream_factory=stream, on_chunk=on_chunk, on_tool_chunk=lambda chunks: None,
        )
        assert result.response_metadata["stream_incomplete"]
        assert closed == [True]

    asyncio.run(main=scenario())
