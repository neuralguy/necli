from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from necli.core.models.provider_messages import BaseMessage
from necli.infrastructure.providers._retry import StreamIncompleteError, stream_with_throttle_retry
from necli.infrastructure.providers.base import BaseProvider


def _start_sse_server(*, empty_responses: int, usage_only: bool = False):
    state = {"count": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            state["count"] += 1
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if state["count"] <= empty_responses:
                if usage_only:
                    self.wfile.write(
                        b'data: {"usage":{"prompt_tokens":10,"completion_tokens":0},"choices":[]}\n\n'
                    )
                    self.wfile.write(b"data: [DONE]\n\n")
                return
            self.wfile.write(
                (
                    "data: "
                    + json.dumps(
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": "STREAM_RECOVERED_88"},
                                    "finish_reason": "stop",
                                }
                            ]
                        }
                    )
                    + "\n\n"
                ).encode()
            )
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def _provider(server):
    provider = BaseProvider(model="mock")
    provider._api_url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    provider._provider_name = "mock"
    provider._api_credentials = [{"key": "test-key"}]
    return provider


def test_http_200_empty_sse_body_raises_stream_incomplete_error():
    server, thread, state = _start_sse_server(empty_responses=999)
    try:
        provider = _provider(server)

        async def invoke():
            return [
                chunk
                async for chunk in provider.astream([BaseMessage(role="user", content="test")])
            ]

        with pytest.raises(StreamIncompleteError, match="no model SSE events"):
            asyncio.run(invoke())
        assert state["count"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_retry_wrapper_recovers_answer_after_empty_sse_response(monkeypatch):
    server, thread, state = _start_sse_server(empty_responses=1)
    monkeypatch.setattr(
        "necli.infrastructure.providers._retry._backoff_delay", lambda attempt, exc: 0.0
    )
    try:
        provider = _provider(server)

        async def invoke():
            return await stream_with_throttle_retry(
                lambda: provider.astream([BaseMessage(role="user", content="test")]),
                lambda text: None,
            )

        result = asyncio.run(invoke())
        assert result.content == "STREAM_RECOVERED_88"
        assert state["count"] == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_usage_only_sse_before_done_raises_stream_incomplete_error():
    server, thread, state = _start_sse_server(empty_responses=999, usage_only=True)
    try:
        provider = _provider(server)

        async def invoke():
            return [
                chunk
                async for chunk in provider.astream([BaseMessage(role="user", content="test")])
            ]

        with pytest.raises(StreamIncompleteError, match="no model response before"):
            asyncio.run(invoke())
        assert state["count"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
