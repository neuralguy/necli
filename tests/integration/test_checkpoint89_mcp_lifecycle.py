from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from necli.core.models.tools import ToolCall
from necli.infrastructure.integrations.runtime import IntegrationRuntime
from necli.infrastructure.tools import mcp_client
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


@pytest.fixture
def fake_mcp_transport(monkeypatch):
    calls = []
    lifetimes = []

    class Parameters:
        def __init__(self, **kwargs):
            self.config = kwargs

    @asynccontextmanager
    async def transport(params):
        lifetimes.append([params.config["command"], "opened"])
        try:
            yield object(), object()
        finally:
            lifetimes[-1].append("closed")

    class Session:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            self.task = asyncio.current_task()
            return self

        async def __aexit__(self, *args):
            assert asyncio.current_task() is self.task, "MCP session closed from a different task"

        async def initialize(self):
            assert asyncio.current_task() is self.task

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="lookup",
                        description="Lookup fixture",
                        input_schema={
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                            "required": ["query"],
                        },
                    )
                ]
            )

        async def call_tool(self, name, arguments):
            assert asyncio.current_task() is self.task, "Call switched out of the owning MCP task"
            calls.append((name, arguments))
            if arguments.get("query") == "BOOM":
                raise RuntimeError("fixture server rejected call")
            is_error = arguments.get("query") == "FAIL"
            return SimpleNamespace(
                is_error=is_error,
                content=[
                    SimpleNamespace(
                        type="text",
                        text=("tool failed" if is_error else "RESULT:" + arguments["query"]),
                    )
                ],
            )

    monkeypatch.setattr(mcp_client, "StdioServerParameters", Parameters)
    monkeypatch.setattr(mcp_client, "stdio_client", transport)
    monkeypatch.setattr(mcp_client, "ClientSession", Session)
    return calls, lifetimes


def _configured_runtime(monkeypatch, fake_mcp_transport):
    registry = ToolRegistry()
    runtime = IntegrationRuntime(registry=registry)
    configs = [{"id": "fixture", "transport": "stdio", "command": "fake-server", "enabled": True}]
    monkeypatch.setattr(
        "necli.infrastructure.integrations.runtime.mcp_config.list_servers", lambda: configs
    )
    monkeypatch.setattr(
        "necli.infrastructure.integrations.runtime.lsp_config.list_servers", lambda: []
    )
    return runtime, registry


def test_mcp_connect_register_dispatch_reconnect_disconnect(fake_mcp_transport, monkeypatch):
    calls, lifetimes = fake_mcp_transport
    runtime, registry = _configured_runtime(monkeypatch, fake_mcp_transport)
    try:
        lsp_count, mcp_count = runtime.start()
        assert (lsp_count, mcp_count) == (0, 1)
        registered = registry.get(name="mcp__fixture__lookup")
        assert registered is not None
        assert registered.descriptor.input_schema["required"] == ["query"]
        call = ToolCall(command="lookup", tool_name="mcp__fixture__lookup", args={"query": "hello"})
        result = registered.handler(call=call)
        assert result.status == "ok" and result.output == "RESULT:hello"
        assert calls == [("lookup", {"query": "hello"})]
        assert runtime.reconnect_mcp(server_id="fixture") == 1
        again = registry.get(name="mcp__fixture__lookup")
        assert again is not None
        assert again.handler(call=call).status == "ok"
        runtime.disconnect_mcp(server_id="fixture")
        assert registry.get(name="mcp__fixture__lookup") is None
        assert len(lifetimes) == 2
        assert all(record[-1] == "closed" for record in lifetimes)
    finally:
        runtime.close()


def test_mcp_tool_error_propagates_to_agent_result(fake_mcp_transport, monkeypatch):
    runtime, registry = _configured_runtime(monkeypatch, fake_mcp_transport)
    try:
        assert runtime.start() == (0, 1)
        handler = registry.get(name="mcp__fixture__lookup").handler
        result = handler(
            call=ToolCall(
                command="lookup", tool_name="mcp__fixture__lookup", args={"query": "FAIL"}
            )
        )
        assert result.status == "error", (
            "An MCP CallToolResult(isError=True) must not be reported as success"
        )
        assert "tool failed" in result.output
    finally:
        runtime.close()


def test_mcp_concurrent_calls_and_server_exception(fake_mcp_transport, monkeypatch):
    calls, _ = fake_mcp_transport
    runtime, registry = _configured_runtime(monkeypatch, fake_mcp_transport)
    try:
        assert runtime.start() == (0, 1)
        handler = registry.get(name="mcp__fixture__lookup").handler

        def execute(n):
            return handler(
                call=ToolCall(
                    command="lookup",
                    tool_name="mcp__fixture__lookup",
                    args={"query": str(n)},
                )
            )

        # Different callers use the one session-owning event-loop task, not
        # new asyncio loops or cross-task anyio context manager exits.
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(execute, range(12)))
        assert [r.output for r in results] == [f"RESULT:{n}" for n in range(12)]
        assert all(r.status == "ok" for r in results)
        assert len(calls) == 12

        failure = handler(
            call=ToolCall(
                command="lookup",
                tool_name="mcp__fixture__lookup",
                args={"query": "BOOM"},
            )
        )
        assert failure.status == "error" and "fixture server rejected call" in failure.output
        # An exception in one tool call does not destroy the server session.
        assert execute("after").output == "RESULT:after"
    finally:
        runtime.close()
