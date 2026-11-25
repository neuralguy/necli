import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest


from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Failed, ModelRetryScheduled
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelConversation
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter


@pytest.mark.parametrize("wire", ["anthropic", "aiohttp"])
def test_anthropic_sse_preserves_split_unicode_and_ascii(wire):
    """Exercise UTF-8 decoding across both real Anthropic SSE transports"""
    if wire == "aiohttp":
        pytest.importorskip(modname="aiohttp")
    text = "ASCII 漢😀é"
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return None

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            payload = ("event: content_block_delta\ndata: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}, ensure_ascii=False) + "\n\nevent: message_stop\ndata: {\"type\":\"message_stop\"}\n\n").encode()
            marker = "😀".encode()
            split = payload.index(marker) + 2
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(payload[:split])
            self.wfile.flush()
            self.wfile.write(payload[split:])
            requests.append(True)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider = AnthropicProvider(model="mock", max_tokens=100)
    provider._base_url = f"http://127.0.0.1:{server.server_port}"
    provider._api_credentials = [{"key": "test", "main": True}]
    provider._use_aiohttp = wire == "aiohttp"

    async def collect():
        chunks = [chunk async for chunk in provider._astream_anthropic({"stream": True})]
        return chunks

    try:
        chunks = asyncio.run(collect())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert requests
    assert "".join(chunk.content for chunk in chunks) == text
    assert chunks[-1].response_metadata["stream_complete"] is True


@pytest.mark.parametrize("wire", ["openai", "anthropic", "aiohttp"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["503", "429", "proxy", "recover"])
def test_http_retries_are_bounded_and_visible(monkeypatch, wire, stream, failure):
    """Exercise real HTTP failures through the shared retry owner and CLI presenter"""
    if wire == "aiohttp":
        pytest.importorskip(modname="aiohttp")

    monkeypatch.setattr(target="necli.infrastructure.providers._retry._backoff_delay", name=lambda attempt, exc: 0)
    requests = []
    display = []
    retry_events = []

    class Handler(BaseHTTPRequestHandler):
        """Serve scripted provider failures and successful responses"""

        def log_message(self, format, *args):
            """Keep the local HTTP server quiet"""
            return None

        def do_POST(self):
            """Return a transient failure or a protocol-specific response"""
            self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(self.headers.get("Authorization") or self.headers.get("x-api-key"))
            status = 503

            if failure == "429":
                status = 429

            if failure == "proxy" or (failure == "recover" and len(requests) == 2):
                status = 200

            self.send_response(code=status)

            if stream:
                self.send_header(keyword="Content-Type", value="text/event-stream")
            else:
                self.send_header(keyword="Content-Type", value="application/json")

            self.end_headers()

            if status != 200:
                self.wfile.write(b"upstream unavailable")
                return

            text = "ok"

            if failure == "proxy":
                text = "ask_proxy HTTP error 503: upstream unavailable"

            if wire == "openai":
                if stream:
                    data = {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]}
                    self.wfile.write(f"data: {json.dumps(obj=data)}\n\ndata: [DONE]\n\n".encode())
                else:
                    data = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
                    self.wfile.write(json.dumps(obj=data).encode())
            elif stream:
                events = [
                    ("message_start", {"type": "message_start", "message": {"usage": {}}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}),
                    ("message_stop", {"type": "message_stop"}),
                ]

                for name, data in events:
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(obj=data)}\n\n".encode())

            else:
                data = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": {}}
                self.wfile.write(json.dumps(obj=data).encode())

    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    if wire == "openai":
        provider = BaseProvider(model="mock")
        provider._api_url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    else:
        provider = AnthropicProvider(model="mock", max_tokens=100)
        provider._base_url = f"http://127.0.0.1:{server.server_port}"
        provider._use_aiohttp = wire == "aiohttp"

    provider._api_credentials = [{"key": "first", "main": True}, {"key": "second"}]
    presenter = RichAgentPresenter(
        projection=SimpleNamespace(emit=lambda *, event: display.append(event), stream=SimpleNamespace(emit=lambda *, event: None)),
        shell=None, ui=SimpleNamespace(), processes=None,
    )

    class Sink:
        """Forward provider retry events through the actual terminal presenter"""

        def emit(self, *, event):
            """Capture and present retry scheduling"""
            retry_events.append(event)
            presenter.emit(event=event)

    conversation = ProviderModelConversation(
        selection=ModelSelection(provider_id="mock", model_id="mock"),
        _provider=provider,
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
        event_sink=Sink(),
    )
    request = ModelRequest(messages=(ModelMessage(role="user", content="hello"),), system_prompt="", stream=stream)

    async def collect():
        """Consume text and terminal model events"""
        return [event async for event in conversation.events(request=request)]

    try:
        events = asyncio.run(main=collect())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    expected_retries = 6

    if failure == "recover":
        expected_retries = 1
        assert events[-1].message.content == "ok"
    else:
        assert isinstance(events[-1], Failed)

    assert len(requests) == expected_retries + 1
    scheduled = [event for event in retry_events if isinstance(event, ModelRetryScheduled)]
    assert [event.attempt for event in scheduled] == list(range(1, expected_retries + 1))
    assert all(event.total == 6 for event in scheduled)
    displayed_retries = [event for event in display if event.kind == "retry"]
    assert [event.attempt for event in displayed_retries] == list(range(1, expected_retries + 1))
    assert all(event.total == 6 and event.error for event in displayed_retries)

    if failure == "429":
        assert requests[0] != requests[1]
        assert requests[0] == requests[2]
