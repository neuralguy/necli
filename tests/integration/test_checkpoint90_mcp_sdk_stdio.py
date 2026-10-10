from __future__ import annotations

import sys

from necli.infrastructure.tools.mcp_client import MCPManager


def test_sdk_client_connects_to_real_stdio_server(tmp_path):
    """Exercise SDK tool discovery, successful calls, and server-side failures"""
    server_script = tmp_path / "real_mcp_server.py"
    server_script.write_text(
        "from mcp.server import MCPServer\n"
        'mcp = MCPServer(name="stdio-test")\n'
        "@mcp.tool()\n"
        "def echo(value: str) -> str:\n"
        '    """Echo a value"""\n'
        '    return "MCP_REPLY:" + value\n'
        "@mcp.tool()\n"
        "def fail() -> str:\n"
        '    """Report a tool failure"""\n'
        '    raise ValueError("MCP_FAILURE")\n'
        'mcp.run(transport="stdio")\n',
        encoding="utf-8",
    )
    manager = MCPManager()
    try:
        server = manager.connect(
            {
                "id": "sdk",
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-u", str(server_script)],
            }
        )
        assert server.status == "connected", server.error
        assert {tool.name for tool in manager.list_tools()} == {"echo", "fail"}
        result = manager.call_tool("mcp__sdk__echo", {"value": "OK"}, timeout=5)
        assert result.status == "ok", result
        assert "MCP_REPLY:OK" in result.output
        failure = manager.call_tool(full_name="mcp__sdk__fail", args={}, timeout=5)
        assert failure.status == "error", failure
        assert "MCP_FAILURE" in failure.output
    finally:
        manager.shutdown()
