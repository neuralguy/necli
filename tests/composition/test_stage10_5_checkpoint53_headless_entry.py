from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from click.testing import CliRunner


def test_headless_invocation_is_composed_and_isolated(monkeypatch, tmp_path):
    """Headless binds a real provider registry, settings and per-run factory."""
    import necli.bootstrap.lifecycle
    from necli.bootstrap.terminal_root import build_headless_invocation
    from necli.interfaces.headless.bootstrap import HeadlessRunDependencies
    from necli.interfaces.headless.command import HeadlessInvocation

    monkeypatch.setattr(
        necli.bootstrap.lifecycle.ApplicationLifecycle, "initialize_data", lambda self: None
    )
    first = build_headless_invocation()
    second = build_headless_invocation()
    assert isinstance(first, HeadlessInvocation)
    assert isinstance(first.services, HeadlessRunDependencies)
    assert first.permissions is not second.permissions
    assert first.services.settings is not second.services.settings
    assert first.services.providers is not second.services.providers
    assert callable(first.services.create_agent_run)


def test_root_group_resolves_headless_only_after_click_validation(monkeypatch):
    """Invalid arguments and help cannot force a heavy composition import."""
    import necli.cli as main
    from necli.bootstrap import terminal_entry

    monkeypatch.setattr(main, "initialize_process", lambda: None)
    never = Mock(side_effect=AssertionError("runtime constructed before execution"))
    monkeypatch.setattr(terminal_entry, "_exec_composed_runtime", never)
    for args in (["run", "--help"], ["run", "--json", "--full-json", "hi"]):
        result = CliRunner().invoke(main.cli, args)
        assert result.exit_code in (0, 2), result.output
    never.assert_not_called()


def test_real_headless_composition_executes_with_stub_agent(monkeypatch, tmp_path):
    """Production adapters reach the execution seam without external API access."""
    import necli.bootstrap.lifecycle
    import necli.cli as main
    from necli.bootstrap.terminal_root import build_headless_invocation

    monkeypatch.setattr(main, "initialize_process", lambda: None)
    monkeypatch.setattr(
        necli.bootstrap.lifecycle.ApplicationLifecycle, "initialize_data", lambda self: None
    )
    invocation = build_headless_invocation()
    fake_run = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(text="local-agent-answer")),
        close=AsyncMock(),
    )
    create_run = Mock(return_value=fake_run)
    invocation = replace(
        invocation, services=replace(invocation.services, create_agent_run=create_run)
    )
    result = CliRunner().invoke(
        main.cli,
        ["run", "--base-url", "http://127.0.0.1:9999/v1", "--model", "local-model", "--json", "hi"],
        input="",
        obj=invocation,
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.stdout)["text"] == "local-agent-answer"
    assert create_run.call_args.kwargs["working_directory"] == os.getcwd()
    fake_run.execute.assert_awaited_once()
    fake_run.close.assert_awaited_once()


def test_python_module_run_fails_cleanly_for_unknown_provider(tmp_path):
    """Unlike the old root group, 'python -m necli run' has real dependencies."""
    src = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "necli",
            "run",
            "--json",
            "--api",
            "__unconfigured_probe__",
            "probe",
        ],
        cwd=tmp_path,
        input="",
        text=True,
        capture_output=True,
        timeout=22,
        env={
            **os.environ,
            "PYTHONPATH": str(src),
            "NECLI_HOME": str(tmp_path / "data"),
            "LOGURU_AUTOINIT": "0",
            "TERM": "xterm",
        },
        check=False,
    )
    assert result.returncode == 2, (result.stdout, result.stderr)
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert "API provider not found" in data["error"]
    assert "must be supplied by composition" not in result.stdout

