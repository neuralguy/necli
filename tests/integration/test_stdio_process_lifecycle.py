from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import mcp
import mcp.client.stdio

from necli.infrastructure.tools import mcp_client

_SERVER = r"""
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get('method')
    if method == 'initialize':
        result = {'capabilities': {'tools': {}}, 'serverInfo': {'name': 'test', 'version': '1'}, 'protocolVersion': '2025-03-26'}
    elif method == 'tools/list':
        result = {'tools': [{'name': 'lookup', 'description': 'Fixture', 'inputSchema': {'type': 'object'}}]}
    elif method == 'tools/call':
        value = msg['params']['arguments']['query']
        if value == 'CRASH':
            os._exit(17)
        result = {'isError': value == 'FAIL', 'content': [{'type': 'text', 'text': 'RESULT:' + value}]}
    else:
        continue
    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)
"""


def test_stdio_subprocess_lifecycle_and_crash(tmp_path, monkeypatch):
    script = tmp_path / "mcp_stdio_fixture.py"
    script.write_text(_SERVER)
    children = []

    class Parameters:
        def __init__(self, **kwargs):
            self.command = kwargs["command"]
            self.args = kwargs.get("args", [])

    @asynccontextmanager
    async def transport(*, server):
        """Run the fixture server over actual subprocess pipes"""
        proc = await asyncio.create_subprocess_exec(
            server.command,
            *server.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        children.append(proc)
        try:
            yield proc.stdout, proc.stdin
        finally:
            if proc.stdin and not proc.stdin.is_closing():
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

    class Session:
        def __init__(self, *, read_stream, write_stream):
            """Bind the fixture session to its subprocess streams"""
            self.read = read_stream
            self.write = write_stream
            self.serial = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def rpc(self, method, params=None):
            self.serial += 1
            self.write.write(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": self.serial,
                            "method": method,
                            "params": params or {},
                        }
                    )
                    + "\n"
                ).encode()
            )
            await self.write.drain()
            response = await asyncio.wait_for(self.read.readline(), timeout=2)
            if not response:
                raise ConnectionError("MCP child closed its stdout")
            return json.loads(response)["result"]

        async def initialize(self):
            return await self.rpc("initialize")

        async def list_tools(self):
            result = await self.rpc("tools/list")
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name=t["name"],
                        description=t["description"],
                        input_schema=t["inputSchema"],
                    )
                    for t in result["tools"]
                ]
            )

        async def call_tool(self, name, arguments):
            result = await self.rpc("tools/call", {"name": name, "arguments": arguments})
            return SimpleNamespace(
                is_error=result["isError"],
                content=[SimpleNamespace(**entry) for entry in result["content"]],
            )

    monkeypatch.setattr(mcp, "StdioServerParameters", Parameters)
    monkeypatch.setattr(mcp.client.stdio, "stdio_client", transport)
    monkeypatch.setattr(mcp, "ClientSession", Session)

    manager = mcp_client.MCPManager()
    try:
        cfg = {"id": "child", "command": sys.executable, "args": ["-u", str(script)]}
        assert manager.connect(cfg).status == "connected"
        assert [t.name for t in manager.list_tools()] == ["lookup"]
        name = "mcp__child__lookup"
        assert manager.call_tool(name, {"query": "hello"}).output == "RESULT:hello"
        failure = manager.call_tool(name, {"query": "FAIL"})
        assert failure.status == "error" and failure.exit_code == 1
        crashed = manager.call_tool(name, {"query": "CRASH"}, timeout=2)
        assert crashed.status == "error" and "closed its stdout" in crashed.output
        manager.disconnect("child")
        assert manager.servers["child"].status == "disconnected"
        assert all(proc.returncode is not None for proc in children), children
        # Reconnection must start a new OS process, not reuse dead pipes.
        assert manager.connect(cfg).status == "connected"
        assert manager.call_tool(name, {"query": "after"}).output == "RESULT:after"
    finally:
        manager.shutdown()
    assert len(children) == 2
    assert all(proc.returncode is not None for proc in children)
