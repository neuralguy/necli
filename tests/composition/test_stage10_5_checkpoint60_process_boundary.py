from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(condition=sys.platform == "win32", reason="POSIX process replacement contract")
def test_terminal_dispatch_preserves_original_executable_and_args(monkeypatch):
    """Enter the worker with the executable name needed for session resume"""
    from necli.bootstrap import terminal_entry

    captured = {}

    def fake_exec(*, file, args, env):
        captured.update(argv=args, environment=env)
        raise RuntimeError("mock-exec")

    monkeypatch.setattr(terminal_entry.os, "execvpe", fake_exec)
    monkeypatch.setattr(terminal_entry.sys, "argv", ["/usr/bin/necli", "cli", "--model", "m"])
    with pytest.raises(RuntimeError, match="mock-exec"):
        terminal_entry._exec_composed_runtime()
    assert captured["argv"] == [sys.executable, "-m", "necli.runtime", "cli", "--model", "m"]
    assert captured["environment"]["NECLI_ORIGINAL_ARGV0"] == "/usr/bin/necli"
    assert str(Path(terminal_entry.__file__).resolve().parents[2]) in captured["environment"]["PYTHONPATH"].split(os.pathsep)


def test_runtime_worker_binds_production_invocation_with_original_program_name(monkeypatch):
    """Bind the selected terminal root and preserve its resume executable"""
    import necli.runtime as main_runtime
    from necli.bootstrap import terminal_root

    seen = {}
    expected = object()
    monkeypatch.setattr(terminal_root, "build_terminal_invocation", lambda: expected)
    monkeypatch.setattr(main_runtime, "cli", lambda **kwargs: seen.update(kwargs))
    monkeypatch.setattr(sys, "argv", ["runtime.py", "cli", "--model", "m"])
    monkeypatch.setenv("NECLI_ORIGINAL_ARGV0", "/bin/necli")
    main_runtime.main()
    assert seen["obj"] is expected
    assert seen["args"] == ["cli", "--model", "m"]
    assert sys.argv[0] == "/bin/necli"
    assert "NECLI_ORIGINAL_ARGV0" not in os.environ


def test_run_returns_json_error_for_unconfigured_api_with_piped_input(tmp_path):
    """Read stdin and preserve the JSON error and exit code"""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "necli",
            "run",
            "--json",
            "--api",
            "__unconfigured_api__",
            "probe",
        ],
        cwd=tmp_path,
        input="piped extra prompt\n",
        text=True,
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
            "NECLI_HOME": str(tmp_path / "home"),
            "LOGURU_AUTOINIT": "0",
        },
        timeout=25,
    )
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert json.loads(result.stdout) == {"ok": False, "error": "API provider not found: __unconfigured_api__"}

