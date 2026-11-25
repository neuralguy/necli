from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(condition=sys.platform == "win32", reason="POSIX process replacement contract")
def test_runtime_process_replacement_preserves_original_argv_and_stdin(monkeypatch):
    """Consume piped input once, forwarding it via an inherited descriptor, not argv/env."""
    from necli.bootstrap import terminal_entry

    captured = {}

    def fake_exec(*, file, args, env):
        captured.update(executable=file, argv=args, environment=env)
        descriptor = int(env["NECLI_STDIN_FD"])
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            captured["stdin"] = stream.read()
        raise RuntimeError("mock-exec")

    monkeypatch.setattr(terminal_entry.os, "execvpe", fake_exec)
    monkeypatch.setattr(terminal_entry.sys, "argv", ["/usr/bin/necli", "run", "--json", "hello"])
    with pytest.raises(RuntimeError, match="mock-exec"):
        terminal_entry._exec_composed_runtime(piped_input="confidential stdin\n")

    assert captured["executable"] == sys.executable
    assert captured["argv"] == [sys.executable, "-m", "necli.runtime", "run", "--json", "hello"]
    assert captured["stdin"] == b"confidential stdin\n"
    assert captured["environment"]["NECLI_ORIGINAL_ARGV0"] == "/usr/bin/necli"
    assert "confidential stdin" not in repr(captured["argv"]) + repr(captured["environment"])
    assert str(Path(terminal_entry.__file__).resolve().parents[2]) in captured["environment"][
        "PYTHONPATH"
    ].split(os.pathsep)


@pytest.mark.skipif(condition=sys.platform == "win32", reason="POSIX process replacement contract")
def test_terminal_dispatch_forwards_original_args_without_stdin_descriptor(monkeypatch):
    """An interactive TTY must not allocate a synthetic input descriptor."""
    from necli.bootstrap import terminal_entry

    captured = {}

    def fake_exec(*, file, args, env):
        captured.update(argv=args, environment=env)
        raise RuntimeError("mock-exec")

    monkeypatch.setattr(terminal_entry.os, "execvpe", fake_exec)
    monkeypatch.setattr(terminal_entry.sys, "argv", ["/usr/bin/necli", "cli", "--model", "m"])
    with pytest.raises(RuntimeError, match="mock-exec"):
        terminal_entry._exec_composed_runtime()
    assert captured["argv"][-3:] == ["cli", "--model", "m"]
    assert "NECLI_STDIN_FD" not in captured["environment"]


def test_runtime_worker_binds_production_invocation_with_original_program_name(monkeypatch):
    """Worker uses statically imported root factories and preserves resume argv0."""
    import necli.runtime as main_runtime

    seen = {}
    expected = object()
    monkeypatch.setattr(main_runtime, "build_headless_invocation", lambda: expected)
    monkeypatch.setattr(main_runtime, "cli", lambda **kwargs: seen.update(kwargs))
    monkeypatch.setattr(sys, "argv", ["runtime.py", "run", "--json", "hello"])
    monkeypatch.setenv("NECLI_ORIGINAL_ARGV0", "/bin/necli")
    main_runtime.main()
    assert seen["obj"] is expected
    assert seen["args"] == ["run", "--json", "hello"]
    assert sys.argv[0] == "/bin/necli"
    assert "NECLI_ORIGINAL_ARGV0" not in os.environ


def test_process_boundary_returns_json_error_for_unconfigured_api(tmp_path):
    """Production entry crosses into the worker, preserving stdout and exit code."""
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
    assert json.loads(result.stdout)["error"].endswith("__unconfigured_api__")

