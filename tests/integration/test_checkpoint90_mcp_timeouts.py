from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from necli.infrastructure.tools import mcp_client


@pytest.mark.parametrize("scenario", ["timeout", "disconnect"])
def test_expired_queued_tool_call_is_never_executed(monkeypatch, scenario):
    entered = threading.Event()
    seen = []

    class Params:
        def __init__(self, **options):
            self.options = options

    @asynccontextmanager
    async def transport(params):
        yield object(), object()

    class Session:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(name="effect", description="", input_schema={"type": "object"})
                ]
            )

        async def call_tool(self, name, arguments):
            seen.append(arguments["id"])
            if arguments["id"] == "blocking":
                entered.set()
                await asyncio.sleep(0.3)
            return SimpleNamespace(
                is_error=False, content=[SimpleNamespace(type="text", text="ok")]
            )

    monkeypatch.setattr(mcp_client, "StdioServerParameters", Params)
    monkeypatch.setattr(mcp_client, "stdio_client", transport)
    monkeypatch.setattr(mcp_client, "ClientSession", Session)
    manager = mcp_client.MCPManager()
    try:
        assert manager.connect({"id": "fixture", "command": "fake"}).status == "connected"
        with ThreadPoolExecutor(max_workers=2) as pool:
            running = pool.submit(manager.call_tool, "mcp__fixture__effect", {"id": "blocking"}, 2)
            assert entered.wait(2)
            if scenario == "timeout":
                timed_out = manager.call_tool(
                    "mcp__fixture__effect", {"id": "must_not_run"}, timeout=0.02
                )
                assert timed_out.status == "error" and "TimeoutError" in timed_out.output
            else:
                waiting = pool.submit(
                    manager.call_tool, "mcp__fixture__effect", {"id": "must_not_run"}, 2
                )
                time.sleep(0.05)
                manager.disconnect("fixture")
                timed_out = waiting.result(timeout=2)
                assert timed_out.status == "error" and "disconnect" in timed_out.output.lower()
            assert running.result(timeout=2).status == "ok"
        if scenario == "timeout":
            # Allow time for the queue to process the expired command, if it is buggy.
            manager._submit(asyncio.sleep(0.1), timeout=2)
        assert seen == ["blocking"], seen
        if scenario == "timeout":
            assert (
                manager.call_tool("mcp__fixture__effect", {"id": "later"}, timeout=2).status == "ok"
            )
            assert seen == ["blocking", "later"]
    finally:
        manager.shutdown()
