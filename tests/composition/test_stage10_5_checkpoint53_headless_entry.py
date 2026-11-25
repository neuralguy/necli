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


def test_headless_invocations_have_independent_permissions_settings_and_providers(monkeypatch):
    import necli.bootstrap.lifecycle
    from necli.bootstrap.headless_root import build_headless_invocation

    monkeypatch.setattr(
        necli.bootstrap.lifecycle.ApplicationLifecycle, "initialize_data", lambda self: None
    )
    first = build_headless_invocation()
    second = build_headless_invocation()
    assert first.permissions is not second.permissions
    assert first.services.settings is not second.services.settings
    assert first.services.providers is not second.services.providers


def test_root_group_resolves_headless_only_after_click_validation(monkeypatch):
    """Invalid arguments and help cannot force a heavy composition import."""
    import necli.cli as main
    from necli.bootstrap import terminal_entry

    never = Mock(side_effect=AssertionError("process initialized before validation"))
    monkeypatch.setattr(main, "initialize_process", never)
    monkeypatch.setattr(terminal_entry, "initialize_process", never)

    for args, expected_exit_code in ((["run", "--help"], 0), (["run", "--json", "--full-json", "hi"], 2), (["run", "--json"], 2)):
        result = CliRunner().invoke(main.cli, args, input="")
        assert result.exit_code == expected_exit_code, result.output

    never.assert_not_called()


def test_headless_cli_executes_and_closes_composed_agent(monkeypatch):
    """Production adapters reach the execution seam without external API access."""
    import necli.bootstrap.lifecycle
    import necli.cli as main
    from necli.bootstrap import headless_root, terminal_entry

    monkeypatch.setattr(terminal_entry, "initialize_process", lambda **kwargs: None)
    never = Mock(side_effect=AssertionError("run launched another interpreter"))
    monkeypatch.setattr(terminal_entry, "_exec_composed_runtime", never)
    monkeypatch.setattr(
        necli.bootstrap.lifecycle.ApplicationLifecycle, "initialize_data", lambda self: None
    )
    invocation = headless_root.build_headless_invocation()
    fake_run = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(text="local-agent-answer")),
        close=AsyncMock(),
    )
    create_run = Mock(return_value=fake_run)
    invocation = replace(
        invocation, services=replace(invocation.services, create_agent_run=create_run)
    )
    monkeypatch.setattr(headless_root, "build_headless_invocation", lambda: invocation)
    result = CliRunner().invoke(
        main.cli,
        ["run", "--base-url", "http://127.0.0.1:9999/v1", "--model", "local-model", "--json", "hi"],
        input="привет из stdin\n",
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.stdout)["text"] == "local-agent-answer"
    assert create_run.call_args.kwargs["working_directory"] == os.getcwd()
    fake_run.execute.assert_awaited_once()
    assert fake_run.execute.call_args.kwargs["request"].request.text == "hi\n\n--- STDIN ---\nпривет из stdin"
    fake_run.close.assert_awaited_once()
    never.assert_not_called()


def test_python_module_run_fails_cleanly_for_unknown_provider(tmp_path):
    """Resolve the provider through the module entry point"""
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
    assert "__unconfigured_probe__" in data["error"]

