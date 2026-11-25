import os
import sys
from pathlib import Path

import pytest

from necli.infrastructure.tools.lsp_client import _windows_shim_command


def test_windows_cmd_shim_uses_quoted_explicit_arguments(monkeypatch, tmp_path: Path) -> None:
    shim = tmp_path / "server shim.cmd"
    monkeypatch.setattr("necli.infrastructure.tools.lsp_client.sys.platform", "win32")
    monkeypatch.setattr("necli.infrastructure.tools.lsp_client.shutil.which", lambda command: str(shim))
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")

    invocation = _windows_shim_command("server shim", ["--stdio", "directory with spaces"])

    assert invocation[:4] == [r"C:\Windows\System32\cmd.exe", "/d", "/s", "/c"]
    assert invocation[4] == '""' + str(shim) + '" "--stdio" "directory with spaces""'


@pytest.mark.parametrize("argument", ["x&y", "x|y", "x>y", "x%PATH%", "x!y", "x^y", "x(y)"])
def test_windows_cmd_shim_rejects_shell_metacharacters(monkeypatch, argument: str) -> None:
    monkeypatch.setattr("necli.infrastructure.tools.lsp_client.sys.platform", "win32")
    monkeypatch.setattr("necli.infrastructure.tools.lsp_client.shutil.which", lambda command: command)
    with pytest.raises(ValueError, match="metacharacters"):
        _windows_shim_command("server.cmd", [argument])


def test_windows_native_batch_lsp_stdio_round_trip(tmp_path: Path) -> None:
    """Exercise a local .cmd shim and its process teardown on native Windows."""
    if os.name != "nt":
        pytest.skip("requires native Windows cmd.exe")
    from test_lsp_process_diagnostics import _FAKE_SERVER

    from necli.core.models.tools import ToolCall
    from necli.infrastructure.tools.lsp_client import LSPManager, execute_lsp_diagnostics

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("", encoding="utf-8")
    code = project / "target.py"
    code.write_text("value = 1\n", encoding="utf-8")
    script = tmp_path / "fake server.py"
    server_pid = tmp_path / "server.pid"
    fake_server = _FAKE_SERVER.replace(
        "import sys\n",
        "import sys\nimport os\n"
        "with open(os.environ['LSP_SERVER_PID_FILE'], 'w') as pid_file:\n"
        "    pid_file.write(str(os.getpid()))\n",
        1,
    )
    script.write_text(fake_server, encoding="utf-8")
    shim = tmp_path / "local server.cmd"
    shim.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")

    manager = LSPManager()
    manager.init_from_configs(
        [
            {
                "id": "local-cmd",
                "command": str(shim),
                "args": [],
                "env": {"LSP_SERVER_PID_FILE": str(server_pid)},
                "extensions": [".py"],
                "root_markers": ["pyproject.toml"],
            }
        ]
    )
    try:
        result = execute_lsp_diagnostics(
            call=ToolCall(command="diagnostics", tool_name="lsp_diagnostics", args={"path": str(code), "line": 1}),
            manager=manager,
        )
        assert result.status == "ok", result.output
        assert "test warning" in result.output
        key = next(iter(manager.servers))
        pid = int(server_pid.read_text(encoding="utf-8"))
        manager.disconnect_by_key(key)
        assert not manager.servers
        with pytest.raises(OSError):
            os.kill(pid, 0)
    finally:
        manager.shutdown()
