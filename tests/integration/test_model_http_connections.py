import asyncio
import json
import socket
from collections import Counter
from contextlib import aclosing, asynccontextmanager
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.subagent_api import run_api_subagents
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.application.agent.turn import (
    AgentTurn,
    mark_background_wait,
    mark_model_request,
    mark_response_processing,
    mark_tool_execution,
    use_agent_turn,
)
from necli.application.agent.working import wait_for_background
from necli.application.model_access import ApplicationModelAccess
from necli.core.models.agent import ModelSelection, TurnState
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import HumanMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, Failed, TextDelta
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolResult
from necli.infrastructure.providers import _retry, model_gateway
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from tests.agent.subagents.helpers import collaborators, control


class ModelServer:
    """Serve deterministic completions and record actual HTTP/1.1 connections"""

    def __init__(self):
        """Allocate request and peer-closure observations"""
        self.connections = 0
        self.requests = []
        self.closed = {}
        self.handlers = set()
        self.hold = asyncio.Event()
        self.reject_first = False

    async def handle(self, reader, writer):
        """Read multiple HTTP requests from each accepted TCP connection"""
        self.connections += 1
        connection = self.connections
        self.closed[connection] = asyncio.Event()
        self.handlers.add(writer)
        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        try:
            while True:
                header = await reader.readline()

                if not header:
                    break

                headers = {}
                line = await reader.readline()

                while line != b"\r\n":
                    name, value = line.decode().split(":", 1)
                    headers[name.lower()] = value.strip()
                    line = await reader.readline()

                payload = json.loads(await reader.readexactly(int(headers["content-length"])))
                prompt = next(message["content"] for message in payload["messages"] if message["role"] == "user")

                if isinstance(prompt, list):
                    prompt = next(block["text"] for block in prompt if block["type"] == "text")

                self.requests.append((prompt[:24], connection, headers, header.decode().strip()))
                await self.reply(reader=reader, writer=writer, prompt=prompt, payload=payload)
        finally:
            writer.close()
            await writer.wait_closed()
            self.handlers.remove(writer)
            self.closed[connection].set()

    async def reply(self, *, reader, writer, prompt, payload):
        """Return framed SSE or JSON, or leave a test stream open until peer closure"""
        status = "200 OK"
        content_type = "application/json"
        content = "answer"
        anthropic = self.requests[-1][2].get("anthropic-version") == "2023-06-01"

        if self.reject_first and len(self.requests) == 1:
            status = "429 Too Many Requests"
            body = b'{"error":{"message":"rotate"}}'
        elif payload.get("stream"):
            content_type = "text/event-stream"

            if prompt.startswith("worker"):
                content = "FINDINGS\nObserved result\nCODE\nIMPORTS\nnone"

                if "final_answer_format" not in str(payload["messages"]):
                    content = "Incomplete report"

            if anthropic:
                chunk = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": content}}
            else:
                chunk = {"choices": [{"delta": {"content": content}, "finish_reason": None}]}

            body = f"data: {json.dumps(obj=chunk)}\n\n".encode()

            if prompt == "error":
                if anthropic:
                    body += b'event: error\ndata: {"type":"error","error":{"type":"invalid_request_error","message":"broken stream"}}\n\n'
                else:
                    body += b'event: error\ndata: {"message":"broken stream","status":400}\n\n'

            if prompt in {"cancel", "error"}:
                writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: 4096\r\n\r\n".encode() + body)
                await writer.drain()
                await reader.read()
                return

            if anthropic:
                body += b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\ndata: {"type":"message_stop"}\n\n'
            else:
                body += b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

            if anthropic or prompt.startswith("worker"):
                writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nTransfer-Encoding: chunked\r\n\r\n{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n")
                await writer.drain()
                return
        elif anthropic:
            body = json.dumps(obj={"content": [{"type": "text", "text": content}], "stop_reason": "end_turn"}).encode()
        else:
            body = json.dumps(obj={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}).encode()

        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\nSet-Cookie: model=secret; Path=/\r\n\r\n".encode() + body)
        await writer.drain()

    async def wait_closed(self, *, connection):
        """Wait for the server to observe actual peer EOF"""
        await asyncio.wait_for(fut=self.closed[connection].wait(), timeout=3)


@asynccontextmanager
async def serve_models():
    """Run a local server and close all sessions after assertions"""
    server = ModelServer()
    async with await asyncio.start_server(client_connected_cb=server.handle, host="127.0.0.1", port=0) as listener:
        server.url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}"

        try:
            yield server
        finally:
            for writer in tuple(server.handlers):
                writer.close()


@pytest.fixture(params=["openai", "anthropic-httpx", "anthropic-aiohttp"])
def transport(request):
    """Exercise each available Python HTTP transport"""
    if request.param == "anthropic-aiohttp":
        pytest.importorskip(modname="aiohttp")

    return request.param


def model_paths(*, url, transport, timeout=20, idle_timeout=180):
    """Build the production gateway and auxiliary access over the selected transport"""
    if transport == "openai":
        provider = BaseProvider(model="local", timeout=timeout)
        provider._api_url = f"{url}/v1/chat/completions"
    else:
        provider = AnthropicProvider(model="local", timeout=timeout)
        provider._base_url = url
        provider._use_aiohttp = transport == "anthropic-aiohttp"

    provider._api_credentials = [{"key": "local"}]
    gateway = ProviderModelGateway(
        provider_factory=lambda **kwargs: provider,
        settings=SimpleNamespace(get=lambda *, key, default=None: {"stream_idle_timeout": idle_timeout}.get(key, default)),
    )
    selection = ModelSelection(provider_id="local", model_id="local")
    access = ApplicationModelAccess(gateway=gateway, schema_provider=lambda **kwargs: [])
    return provider, gateway.open(selection=selection), access


async def turn(*, operation):
    """Execute the operation using the production turn lifecycle"""
    owner = AgentTurn(operation=operation, is_interrupted=lambda: False)

    with use_agent_turn(turn=owner):
        return await owner.run()


def measure(*, name, started, server):
    """Report timings and TCP counts independently of the reuse assertions"""
    print(f"{name}: {len(server.requests)} requests / {server.connections} TCP / {(perf_counter() - started) * 1000:.1f} ms")


async def request(*, conversation, prompt, stream=True):
    """Verify success through the provider's production invocation path"""
    event = await conversation.invoke(request=ModelRequest(
        messages=(ModelMessage(role="user", content=prompt),), system_prompt="", stream=stream, retry_on_error=prompt == "retry",
    ))
    assert isinstance(event, Completed)
    assert event.message.content == "answer"

    return event.message.content


async def test_turn_reuses_stream_and_helper_connection_without_request_state(monkeypatch, transport):
    """Reuse TCP after tools and during helper calls without persisting cookie or credentials"""
    async with serve_models() as server:
        provider, conversation, helper = model_paths(url=server.url.replace("127.0.0.1", "localhost"), transport=transport, timeout=20)
        provider._api_credentials = [{"key": "first"}]
        timeouts = []
        client_options = provider._http_client_kwargs

        async def record_timeout(request):
            """Observe effective timeout on every request sent over keep-alive"""
            timeouts.append(request.extensions["timeout"])

        def options(dynamic_timeout):
            """Attach a request observer without changing the transport"""
            return {**client_options(dynamic_timeout=dynamic_timeout), "event_hooks": {"request": [record_timeout]}}

        monkeypatch.setattr(provider, "_http_client_kwargs", options)

        async def multiple():
            """Alternate streaming and buffered model calls within one turn"""
            for _ in range(8):
                await request(conversation=conversation, prompt="main")

            mark_tool_execution()
            provider._api_credentials = [{"key": "second"}]

            if transport != "openai":
                provider._use_bearer_auth = True

            for _ in range(8):
                result = await helper.request(
                    selection=conversation.selection, messages=[HumanMessage(content="helper" * 6000)], tools=[],
                )
                assert result.content == "answer"

            mark_model_request()
            await request(conversation=conversation, prompt="main")
            return await request(conversation=conversation, prompt="main")

        async def single():
            """Make a streaming request from a fresh turn"""
            return await request(conversation=conversation, prompt="next")

        started = perf_counter()
        assert (await turn(operation=multiple)).state is TurnState.COMPLETED
        await server.wait_closed(connection=server.requests[-1][1])
        assert (await turn(operation=single)).state is TurnState.COMPLETED
        await server.wait_closed(connection=server.requests[-1][1])
        await request(conversation=conversation, prompt="outside", stream=False)
        await request(conversation=conversation, prompt="outside", stream=False)
        measure(name=f"{transport} turn/helper/outside", started=started, server=server)
        assert server.connections == 4
        assert [connection for _, connection, _, _ in server.requests] == [1] * 18 + [2, 3, 4]
        auth = [(headers.get("x-api-key"), headers.get("authorization")) for _, _, headers, _ in server.requests]

        if transport == "openai":
            assert auth[:8] == [(None, "Bearer first")] * 8
        else:
            assert auth[:8] == [("first", None)] * 8

        assert auth[8:] == [(None, "Bearer second")] * 13
        assert all("cookie" not in headers for _, _, headers, _ in server.requests)

        if transport != "anthropic-aiohttp":
            short = {"connect": 30.0, "read": 20, "write": 20, "pool": 20}
            long = {"connect": 30.0, "read": 56, "write": 56, "pool": 56}
            assert timeouts == [short] * 8 + [long] * 8 + [short] * 5


async def test_waiting_turn_closes_while_parallel_workers_keep_separate_connections(tmp_path, transport, monkeypatch):
    """Continue the main turn after launch, release it on waiting, and resume on a fresh socket"""
    async with serve_models() as server:
        provider, conversation, access = model_paths(url=server.url, transport=transport, timeout=60, idle_timeout=60)
        idle_timeouts = []
        transport_timeouts = []
        retry = model_gateway.stream_with_throttle_retry

        async def record_idle(**kwargs):
            """Record the idle timeout while running the real streaming retry loop"""
            idle_timeouts.append(kwargs["idle_timeout"])
            return await retry(**kwargs)

        monkeypatch.setattr(model_gateway, "stream_with_throttle_retry", record_idle)

        if transport == "anthropic-aiohttp":
            client_session = pytest.importorskip(modname="aiohttp").ClientSession
            session_request = client_session._request

            async def record_aiohttp(self, *args, **kwargs):
                """Record read and total deadlines without replacing the HTTP request"""
                timeout = kwargs["timeout"]
                transport_timeouts.append((timeout.connect, timeout.sock_read, timeout.total))
                return await session_request(self, *args, **kwargs)

            monkeypatch.setattr(client_session, "_request", record_aiohttp)
        else:
            client_options = provider._http_client_kwargs

            async def record_httpx(request):
                """Record the connect and read timeouts used by the HTTP request"""
                timeout = request.extensions["timeout"]
                transport_timeouts.append((timeout["connect"], timeout["read"], None))

            def options(dynamic_timeout):
                """Attach the timeout observer to the real HTTP client"""
                return {**client_options(dynamic_timeout=dynamic_timeout), "event_hooks": {"request": [record_httpx]}}

            monkeypatch.setattr(provider, "_http_client_kwargs", options)

        services = collaborators()
        services["model_access"] = access
        corrections = {name: asyncio.Event() for name in ("worker alpha", "worker beta")}
        original_reply = server.reply

        async def hold_workers(*, reader, writer, prompt, payload):
            """Hold each worker's second response until the parent enters waiting"""
            if prompt in corrections and "final_answer_format" in str(payload["messages"]):
                corrections[prompt].set()
                await server.hold.wait()

            await original_reply(reader=reader, writer=writer, prompt=prompt, payload=payload)

        server.reply = hold_workers
        worker_jobs = []

        async def parent():
            """Launch two workers, make another main request, and then enter waiting"""
            await request(conversation=conversation, prompt="parent before launch")
            mark_tool_execution()
            tasks = [SubagentTask(prompt=name, role="scout", model_route="main") for name in corrections]
            worker_jobs.append(asyncio.create_task(coro=run_api_subagents(
                tasks=tasks, proof="", default_provider_id="local", default_model_id="local", event_sink=Mock(),
                run_id="workers", controls=[control() for _ in tasks], max_concurrency=2,
                leases=[None] * len(tasks), project_root=str(tmp_path), provisioner=Mock(),
                preset_service=Mock(), scheduler=SubagentScheduler(), store=Mock(append=AsyncMock()), **services,
            )))
            mark_model_request()
            await request(conversation=conversation, prompt="parent after launch")
            mark_response_processing()

            for arrived in corrections.values():
                await asyncio.wait_for(fut=arrived.wait(), timeout=3)

            context = SimpleNamespace(event_handler=Mock(), waiting_for_background=False)
            assert wait_for_background(ctx=context, results=[ToolResult(name="subagent", status="ok", output="", data={"wait_for_background": True})])
            return ""

        async def resume():
            """Resume through a new turn while retaining routing-independent transport isolation"""
            mark_background_wait()
            mark_model_request()
            return await request(conversation=conversation, prompt="parent resumed")

        started = perf_counter()
        try:
            assert (await turn(operation=parent)).state is TurnState.WAITING_BACKGROUND
            await server.wait_closed(connection=1)
            active_workers = {connection for prompt, connection, _, _ in server.requests if prompt in corrections and not server.closed[connection].is_set()}
        finally:
            server.hold.set()

            for job in worker_jobs:
                results = await asyncio.wait_for(fut=job, timeout=3)

        assert [(result.status, result.iterations) for result in results] == [("ok", 2), ("ok", 2)]
        await turn(operation=resume)
        measure(name=f"{transport} background/parallel", started=started, server=server)
        sockets = {}

        for prompt, connection, _, _ in server.requests:
            sockets.setdefault(prompt, []).append(connection)

        assert server.connections == 4
        assert sockets["parent before launch"] == sockets["parent after launch"] == [1]
        assert sockets["worker alpha"] == [sockets["worker alpha"][0]] * 2
        assert sockets["worker beta"] == [sockets["worker beta"][0]] * 2
        assert {sockets[name][0] for name in corrections} == active_workers == {2, 3}
        assert sockets["parent resumed"] == [4]
        assert Counter(idle_timeouts) == {60: 3, 180: 4}

        if transport == "anthropic-aiohttp":
            main_timeout = (30, None, 60)
        else:
            main_timeout = (30, 60, None)

        assert Counter(transport_timeouts) == {main_timeout: 3, (180, 180, None): 4}

        for connection in (2, 3, 4):
            await server.wait_closed(connection=connection)


@pytest.mark.parametrize("interruption", ["cancel", "error"])
async def test_turn_closes_active_stream_and_idle_pool_on_exit(interruption, transport):
    """Observe closure of the open response and a distinct idle keep-alive socket"""
    async with serve_models() as server, serve_models() as idle:
        _, conversation, _ = model_paths(url=server.url, transport=transport)
        _, idle_conversation, _ = model_paths(url=idle.url, transport=transport)
        partial = asyncio.Event()
        idle_open_on_chunk = []

        def on_chunk(text):
            """Synchronize cancellation on real streamed model data"""
            assert text == "answer"
            idle_open_on_chunk.append(not idle.closed[1].is_set())
            partial.set()

        async def operation():
            """Leave an idle connection in the pool before opening the interrupted stream"""
            await request(conversation=idle_conversation, prompt="idle", stream=False)
            async with aclosing(thing=conversation.events(request=ModelRequest(
                messages=(ModelMessage(role="user", content=interruption),), system_prompt="", retry_on_error=False,
            ))) as events:
                async for event in events:
                    if isinstance(event, TextDelta):
                        on_chunk(text=event.text)
                    elif isinstance(event, Failed):
                        await server.wait_closed(connection=1)
                        raise event.error

            return "unexpected success"

        started = perf_counter()
        job = asyncio.create_task(coro=turn(operation=operation))
        await asyncio.wait_for(fut=partial.wait(), timeout=3)

        if interruption == "cancel":
            job.cancel()

            with pytest.raises(expected_exception=asyncio.CancelledError):
                await job
        else:
            error_type = ValueError

            if transport == "openai":
                error_type = _retry.PermanentAPIError

            with pytest.raises(expected_exception=error_type, match="broken stream"):
                await job

        await server.wait_closed(connection=1)
        await idle.wait_closed(connection=1)
        measure(name=f"{transport} {interruption}", started=started, server=server)
        print(f"{interruption} idle endpoint: {idle.connections} TCP")
        assert idle_open_on_chunk == [True]


@pytest.mark.parametrize("stream", [False, True])
async def test_retry_with_rotated_proxy_reuses_only_the_matching_connection(monkeypatch, stream, transport):
    """Use two real HTTP proxy listeners and verify key rotation in the production retry path"""
    async with serve_models() as first, serve_models() as second:
        provider, conversation, _ = model_paths(url="http://model.invalid", transport=transport)

        if transport != "openai":
            provider._use_bearer_auth = True

        provider._api_credentials = [{"key": "first", "proxy": first.url}, {"key": "second", "proxy": second.url}]
        first.reject_first = True
        monkeypatch.setattr(_retry, "_backoff_delay", lambda *_: 0)

        async def operation():
            """Retry twice through both credentials, reusing only their own sockets"""
            for _ in range(2):
                await request(conversation=conversation, prompt="retry", stream=stream)

            return "answer"

        started = perf_counter()
        assert (await turn(operation=operation)).state is TurnState.COMPLETED
        print(f"{transport} proxy rotation (stream={stream}): {len(first.requests) + len(second.requests)} requests / {first.connections + second.connections} TCP / {(perf_counter() - started) * 1000:.1f} ms")
        assert Counter(headers["authorization"] for _, _, headers, _ in first.requests) == {"Bearer first": 2}
        assert Counter(headers["authorization"] for _, _, headers, _ in second.requests) == {"Bearer second": 1}
        assert first.connections == second.connections == 1
        if transport == "openai":
            assert {line for _, _, _, line in first.requests + second.requests} == {"POST http://model.invalid/v1/chat/completions HTTP/1.1"}
        else:
            assert {line for _, _, _, line in first.requests + second.requests} == {"POST http://model.invalid/v1/messages HTTP/1.1"}

        await first.wait_closed(connection=1)
        await second.wait_closed(connection=1)
