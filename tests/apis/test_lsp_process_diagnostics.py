import sys
from pathlib import Path

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.lsp_client import (
    LSPManager,
    _exec_action,
    execute_lsp_diagnostics,
)

_FAKE_SERVER = r"""
import json
import sys

def send(message):
    payload = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload)
    sys.stdout.buffer.flush()

config_ack = False
while True:
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        if line in (b"\r\n", b"\n"):
            break
        key, _, value = line.decode().partition(":")
        headers[key.lower()] = value.strip()
    length = int(headers["content-length"])
    incoming = json.loads(sys.stdin.buffer.read(length))
    method = incoming.get("method")
    if incoming.get("id") == "ask-config" and "result" in incoming:
        config_ack = True
    elif method == "initialize":
        send({"jsonrpc": "2.0", "id": incoming["id"], "result": {"capabilities": {}}})
        send({"jsonrpc": "2.0", "id": "ask-config", "method": "workspace/configuration", "params": {"items": []}})
    elif method == "textDocument/didOpen":
        uri = incoming["params"]["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {
            "uri": uri, "diagnostics": [{"severity": 2, "range": {"start": {"line": 2, "character": 0}}, "message": "test warning"}]}})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": incoming["id"], "result": None})
    elif method == "exit":
        sys.exit(0)
"""


def test_lsp_real_process_diagnostics(tmp_path: Path) -> None:
    """Open a file via stdio and receive diagnostics from the server"""
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("", encoding="utf-8")
    code = project / "target.py"
    code.write_text("def example():\n    return 42\nexample()\n", encoding="utf-8")
    server_script = tmp_path / "fake_lsp.py"
    server_script.write_text(_FAKE_SERVER, encoding="utf-8")

    manager = LSPManager()
    manager.init_from_configs(
        [
            {
                "id": "fake",
                "command": sys.executable,
                "args": [str(server_script)],
                "extensions": [".py"],
                "root_markers": ["pyproject.toml"],
            }
        ]
    )
    try:
        call = ToolCall(
            command="diagnostics",
            tool_name="lsp_diagnostics",
            args={
                "path": str(code),
                "line": 3,
                "character": 1,
            },
        )
        diagnostic = execute_lsp_diagnostics(call=call, manager=manager)
        assert diagnostic.status == "ok", diagnostic.output
        assert "WARN 3:0" in diagnostic.output
        assert "test warning" in diagnostic.output
        assert len(manager.servers) == 1
    finally:
        manager.shutdown()
    assert not manager.servers
    assert manager._thread is None


def test_lsp_rejects_invalid_arguments_without_starting_server() -> None:
    """Bad tool payloads should produce a tool error without allocating processes."""
    manager = LSPManager()
    for args in (
        {},
        {"path": "a.py", "line": "2"},
        {"path": "a.py", "line": 0},
        {"path": "a.py", "character": True},
        {"path": " ", "line": 1},
        {"path": "a.py", "character": -1},
    ):
        result = _exec_action(
            call=ToolCall(command="diagnostics", args=args),
            action="diagnostics",
            manager=manager,
        )
        assert result.status == "error", (args, result)
        assert result.exit_code == 1
    assert not manager.servers
    assert manager._thread is None
