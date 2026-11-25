from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from necli.bootstrap.headless_root import build_headless_invocation
from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.headless.server import ServeOptions, _AgentHTTPServer


@pytest.fixture
def agent_server(tmp_path):
    """Start a real HTTP listener with production composition and observable runs"""
    state = SimpleNamespace(invocations=[], runs=[], entered=threading.Event())

    def create_invocation():
        """Compose fresh provider, permission, and settings objects per request"""
        invocation = build_headless_invocation()
        state.invocations.append(invocation)

        def create_run(**kwargs):
            """Record the execution boundary and lifecycle of one fake model run"""
            run = SimpleNamespace(closed=False, cancelled=False, kwargs=kwargs)
            state.runs.append(run)

            async def execute(*, request):
                """Produce deterministic chunks and events or exercise failures"""
                prompt = request.request.text

                if prompt == "fail":
                    raise RuntimeError("execution failed")

                if prompt == "wait":
                    state.entered.set()

                    try:
                        await asyncio.sleep(delay=30)
                    except asyncio.CancelledError:
                        run.cancelled = True
                        raise

                if request.on_chunk is not None:
                    request.on_chunk("hello ")
                    request.on_chunk(prompt)

                kwargs["event_sink"].emit(event=ModelResponseReceived(
                    text=f"hello {prompt}",
                    usage={"input_tokens": 20, "output_tokens": 5, "cache_read_tokens": 7},
                ))
                kwargs["event_sink"].emit(event=ToolFinished(
                    call=ToolCall(command="", tool_name="read", args={"path": "example.txt"}),
                    result=ToolResult(name="read", status="ok", output="example output"),
                ))
                return SimpleNamespace(text=f"hello {prompt}")

            async def close():
                """Record that the request released its application resources"""
                run.closed = True

            run.execute = execute
            run.close = close
            return run

        return replace(invocation, services=replace(invocation.services, create_agent_run=create_run))

    options = ServeOptions(
        host="127.0.0.1", port=0, token="server-secret", workdir=str(tmp_path),
        model="mock", api=None, base_url="http://127.0.0.1:9999/v1", api_key="provider-key",
        effort="high", max_tokens=1234, timeout=0.2, allow_all=True,
    )
    server = _AgentHTTPServer(options=options, create_invocation=create_invocation)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.server = server

    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", headers={"Authorization": "Bearer server-secret"}, trust_env=False, timeout=10) as client:
            yield client, state
    finally:
        server.shutdown()
        server.cancel_runs()
        server.server_close()
        thread.join(timeout=3)


def test_http_health_authentication_and_unknown_routes(agent_server):
    """Keep liveness public while rejecting unauthorized agent execution"""
    client, state = agent_server
    response = client.get(url="/health", headers={"Authorization": ""})
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    response = client.post(url="/run", json={"prompt": "hello"}, headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    assert response.json() == {"ok": False, "error": "Unauthorized"}
    response = client.get(url="/missing")
    assert response.status_code == 404
    assert response.json() == {"ok": False, "error": "Not found"}
    assert state.invocations == []


@pytest.mark.parametrize("payload", [{}, {"prompt": " "}, {"prompt": 1}, {"prompt": "x", "stream": 1}, {"prompt": "x", "workdir": "/tmp"}, []])
def test_http_rejects_invalid_payload_without_creating_a_run(agent_server, payload):
    """Reject unsupported argument shapes at the HTTP request boundary"""
    client, state = agent_server
    response = client.post(url="/run", json=payload)
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert state.invocations == []


def test_http_rejects_bad_json_content_type_and_oversized_body(agent_server):
    """Reject malformed envelopes before composing provider dependencies"""
    client, state = agent_server
    response = client.post(url="/run", content="{", headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    response = client.post(url="/run", content="[" * 2000 + "0" + "]" * 2000, headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert response.json()["ok"] is False
    response = client.post(url="/run", content="not json")
    assert response.status_code == 415
    response = client.post(url="/run", json={"prompt": "x" * 1048576})
    assert response.status_code == 413
    assert state.invocations == []


def test_http_json_runs_are_isolated_and_close_resources(agent_server):
    """Execute concurrent requests with private composition and accurate usage"""
    client, state = agent_server

    def post(*, prompt):
        """Submit one request through the actual HTTP connection"""
        return client.post(url="/run", json={"prompt": prompt})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(post, prompt="first")
        second = pool.submit(post, prompt="second")
        responses = [first.result(timeout=10), second.result(timeout=10)]

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["text"] for response in responses] == ["hello first", "hello second"]
    assert all(run.closed for run in state.runs)
    first, second = state.invocations
    assert first.permissions is not second.permissions
    assert first.services.settings is not second.services.settings
    assert first.services.providers is not second.services.providers
    assert first.services.settings_overrides == {"reasoning_effort": "high", "max_tokens": 1234}
    report = responses[0].json()
    assert report["model"] == "mock"
    assert report["stats"] == {
        "duration_sec": report["stats"]["duration_sec"], "model_calls": 1, "tool_calls": 1,
        "input_tokens": 13, "cache_read_tokens": 7, "output_tokens": 5,
    }
    decision = asyncio.run(main=state.runs[0].kwargs["permission_policy"].decide(request=SimpleNamespace(operation="shell")))
    assert decision.allowed is True


def test_http_allow_all_does_not_mutate_configured_permissions(agent_server):
    """Keep a trusted request from granting permissions to another execution"""
    client, state = agent_server
    response = client.post(url="/run", json={"prompt": "trusted"})
    assert response.status_code == 200
    state.server.options = replace(state.server.options, allow_all=False)
    response = client.post(url="/run", json={"prompt": "untrusted"})
    assert response.status_code == 200
    decision = asyncio.run(main=state.runs[1].kwargs["permission_policy"].decide(request=SimpleNamespace(operation="__unconfigured_server_tool__")))
    assert decision.allowed is False


def test_http_sse_publishes_incremental_output_and_final_report(agent_server):
    """Preserve named SSE protocol events and their execution data"""
    client, state = agent_server
    response = client.post(url="/run", json={"prompt": "streamed", "stream": True})
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    events = []

    for block in response.text.strip().split("\n\n"):
        event, data = block.split("\n", maxsplit=1)
        events.append((event, json.loads(s=data.removeprefix("data: "))))

    assert [event for event, data in events] == ["event: chunk", "event: chunk", "event: response", "event: tool", "event: result"]
    assert events[0][1] == {"text": "hello "}
    assert events[1][1] == {"text": "streamed"}
    assert events[2][1] == {"text": "hello streamed", "input_tokens": 13, "cache_read_tokens": 7, "output_tokens": 5}
    assert events[3][1] == {"name": "read", "args": {"path": "example.txt"}, "status": "ok", "exit_code": 0, "output": "example output", "command": ""}
    assert events[4][1]["text"] == "hello streamed"
    assert state.runs[0].closed is True


@pytest.mark.parametrize("stream", [False, True])
def test_http_execution_failure_closes_run_and_reports_error(agent_server, stream):
    """Return runtime failures as HTTP JSON or an SSE error event"""
    client, state = agent_server
    response = client.post(url="/run", json={"prompt": "fail", "stream": stream})

    if stream:
        assert response.status_code == 200
        assert response.text == 'event: error\ndata: {"ok": false, "error": "RuntimeError: execution failed"}\n\n'
    else:
        assert response.status_code == 500
        assert response.json() == {"ok": False, "error": "RuntimeError: execution failed"}

    assert state.runs[0].closed is True


def test_http_unknown_provider_returns_configuration_error(agent_server):
    """Report unavailable model configuration before starting the SSE stream"""
    client, state = agent_server
    state.server.options = replace(state.server.options, base_url=None, api="__missing_server_provider__")
    response = client.post(url="/run", json={"prompt": "hello", "stream": True})
    assert response.status_code == 400
    assert response.json() == {"ok": False, "error": "API provider not found: __missing_server_provider__"}
    assert state.runs == []


def test_http_timeout_cancels_execution_and_closes_run(agent_server):
    """Enforce request deadlines and release the cancelled execution"""
    client, state = agent_server
    response = client.post(url="/run", json={"prompt": "wait"})
    assert response.status_code == 504
    assert response.json() == {"ok": False, "error": "timeout 0.2s exceeded"}
    assert state.runs[0].cancelled is True
    assert state.runs[0].closed is True
    assert state.server.runs == {}


def test_http_shutdown_cancels_active_requests(agent_server):
    """Cancel a running request and close it when the server stops"""
    client, state = agent_server
    state.server.options = replace(state.server.options, timeout=30)

    with ThreadPoolExecutor(max_workers=1) as pool:
        response = pool.submit(client.post, url="/run", json={"prompt": "wait"})
        assert state.entered.wait(timeout=10)
        state.server.cancel_runs()
        result = response.result(timeout=10)

    assert result.status_code == 503
    assert result.json() == {"ok": False, "error": "Server shutting down"}
    assert state.runs[0].cancelled is True
    assert state.runs[0].closed is True
    assert state.server.runs == {}
