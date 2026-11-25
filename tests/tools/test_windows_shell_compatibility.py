import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from necli.core.ports.events import NullEventSink
from necli.infrastructure.hooks import runner
from necli.infrastructure.hooks.schema import HookSpec
from necli.infrastructure.tools import shell, shell_process
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.shell_process import shell_process_args


def test_windows_shell_uses_power_shell_with_utf8(monkeypatch):
    """Select PowerShell with matching UTF-8 console configuration"""
    monkeypatch.setattr(shell_process_args.__globals__["sys"], "platform", "win32")
    command, use_shell = shell_process_args(command="Write-Output 'é'")

    assert use_shell is False
    assert command[0].lower().endswith("powershell.exe")
    assert "$null = & chcp.com 65001" in command[-1]
    assert "$utf8 = [System.Text.UTF8Encoding]::new()" in command[-1]
    assert command[-1].endswith("if (-not $?) { exit 1 }")
    assert "$LASTEXITCODE" not in command[-1]


def test_windows_resume_uses_process_handle_not_closed_popen_thread(monkeypatch):
    """Resume suspended Popen children through their still-open process handle."""
    monkeypatch.setattr(shell_process.sys, "platform", "win32")
    calls = []

    class Function:
        def __call__(self, handle):
            calls.append(handle)
            return 0

    resume = Function()
    monkeypatch.setattr(shell_process.ctypes, "WinDLL", lambda name: SimpleNamespace(NtResumeProcess=resume), raising=False)
    process = SimpleNamespace(_handle=0x123456789, _necli_suspended=True)

    shell_process.resume_windows_process(process=process)

    assert len(calls) == 1 and calls[0].value == 0x123456789
    assert resume.argtypes == [shell_process.ctypes.c_void_p]
    assert resume.restype is shell_process.ctypes.c_long
    assert process._necli_suspended is False


def test_windows_resume_failure_preserves_suspended_state(monkeypatch):
    """Surface resume errors so callers can terminate and clean the owned job."""
    monkeypatch.setattr(shell_process.sys, "platform", "win32")
    monkeypatch.setattr(
        shell_process.ctypes, "WinDLL",
        lambda name: SimpleNamespace(NtResumeProcess=lambda handle: -1), raising=False,
    )
    process = SimpleNamespace(_handle=123, _necli_suspended=True)

    with pytest.raises(OSError, match="NtResumeProcess"):
        shell_process.resume_windows_process(process=process)

    assert process._necli_suspended is True


def test_windows_hooks_share_shell_and_environment(monkeypatch, tmp_path):
    """Use identical shell and encoding contracts for both hook modes"""
    monkeypatch.setattr(shell_process.sys, "platform", "win32")
    monkeypatch.setenv("COMSPEC", "other.exe")
    calls = []
    done = threading.Event()

    def run(**kwargs):
        """Capture synchronous hook invocation arguments"""
        calls.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="café", stderr="")

    class Process:
        def __init__(self, **kwargs):
            """Capture asynchronous hook invocation arguments"""
            calls.append(kwargs)

        def communicate(self, **kwargs):
            """Signal completion of the asynchronous hook"""
            done.set()

    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner.subprocess, "Popen", Process)
    spec = HookSpec(command="Write-Output 'café'")
    assert runner._run_command_hook(spec=spec, payload_json="{}", working_dir=str(tmp_path), event="test") == (0, "café", "")
    runner._spawn_async(spec=spec, payload_json="{}", working_dir=str(tmp_path), event="test")
    assert done.wait(2)
    for call in calls:
        assert call["args"][0] == "powershell.exe"
        assert call["shell"] is False
        assert call["env"]["PYTHONUTF8"] == "1"
        assert call["env"]["PYTHONIOENCODING"] == "utf-8"
        assert call["env"]["NECLI_HOOK_EVENT"] == "test"
    assert calls[0]["args"] == calls[1]["args"]


def test_command_hook_unicode_round_trip(tmp_path):
    """Preserve Unicode payload text through an actual command hook"""
    command = f'"{sys.executable}" -c "import sys; print(sys.stdin.read())"'

    if sys.platform == "win32":
        command = f"& {command}"

    spec = HookSpec(command=command)
    code, stdout, stderr = runner._run_command_hook(
        spec=spec, payload_json='{"text":"café"}', working_dir=str(tmp_path), event="test"
    )
    assert code == 0
    assert '"café"' in stdout
    assert not stderr


def test_windows_tree_failure_and_exit_race(monkeypatch):
    """Surface termination failures unless the process already exited"""
    monkeypatch.setattr(shell_process.sys, "platform", "win32")
    process = SimpleNamespace(pid=123, poll=lambda: None)
    result = SimpleNamespace(returncode=1, args=["taskkill"], stdout=b"", stderr=b"denied")
    monkeypatch.setattr(shell_process.subprocess, "run", lambda *args, **kwargs: result)
    with pytest.raises(subprocess.CalledProcessError):
        shell_process.terminate_process_tree(process=process)
    process.poll = lambda: 0
    shell_process.terminate_process_tree(process=process)
    process.poll = lambda: None
    def fail(*args, **kwargs):
        """Raise a native process-termination permission failure"""
        raise PermissionError("denied")
    monkeypatch.setattr(shell_process.subprocess, "run", fail)
    with pytest.raises(PermissionError):
        shell_process.terminate_process_tree(process=process)
    process.poll = lambda: 0
    shell_process.terminate_process_tree(process=process)


def test_windows_shell_write_and_destructive_policies(monkeypatch):
    """Reject Windows file writes and classify destructive commands"""
    monkeypatch.setattr(shell.sys, "platform", "win32")
    write = "Set-Content -Path blocked.txt -Value test"
    deletion = "Remove-Item C:\\ -Recurse -Force"

    assert shell._is_file_write_via_shell(command=write) is not None
    assert shell._is_blocked(command=deletion) is not None
    assert shell.assess_permission(call=type("Call", (), {"args": {"command": deletion, "background": False}, "tool_name": "shell"})()).risk.level == "destructive"
    for command in ("bcdedit /delete x", "Remove-Item 'C:\\' -Recurse", "del C:\\* /s"):
        assert shell._is_blocked(command=command) is not None

    assert shell._is_blocked(command="Remove-Item build -Recurse -Force") is None
    for command in ("'hello' | Out-File x", "echo test > x", "Add-Content x test"):
        assert shell._is_file_write_via_shell(command=command) is not None


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows PowerShell")
@pytest.mark.parametrize("command,success", [
    ("cmd /c exit 7", False),
    ("cmd /c exit 7; Write-Output ok", True),
    ("Get-Item Z:\\definitely-missing-necli-file", False),
    ("Write-Output ok", True),
])
def test_native_powershell_exit_status(command, success):
    """Reflect final native or cmdlet command success in the exit status"""
    args, use_shell = shell_process_args(command=command)
    result = subprocess.run(args, shell=use_shell, capture_output=True)
    assert (result.returncode == 0) == success


def test_windows_policy_rejects_before_execution(monkeypatch, tmp_path):
    """Apply Windows policy before creating a shell process"""
    monkeypatch.setattr(shell.sys, "platform", "win32")
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    try:
        for command in ("Set-Content blocked.txt test", "Remove-Item C:\\ -Recurse"):
            call = SimpleNamespace(id="test", tool_name="shell", args={"command": command, "background": False})
            result = shell.execute_shell(call=call, background=supervisor, working_directory=tmp_path, cancel_source=None, foreground_timeout_seconds=5)
            assert result.status == "error"
            assert not (tmp_path / "blocked.txt").exists()
    finally:
        supervisor.close()


def test_foreground_shell_decodes_utf8(tmp_path):
    """Decode Unicode output from a real foreground process"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    try:
        command = "python -c \"print('café')\""
        result = shell.execute_shell(
            call=type("Call", (), {"id": "test", "tool_name": "shell", "args": {"command": command, "background": False}})(),
            background=supervisor,
            working_directory=tmp_path,
            cancel_source=None,
            foreground_timeout_seconds=5,
        )
        assert "café" in result.output
    finally:
        supervisor.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-tree runtime check")
def test_background_timeout_terminates_descendant(tmp_path):
    """Stop a descendant when the managed shell exceeds its deadline"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    marker = tmp_path / "descendant.pid"
    child = f"import os,time; open(r'{marker}','w').write(str(os.getpid())); time.sleep(30)"
    command = f'python -c "{child}"'
    job_id = supervisor.start_background(command=command, cwd=str(tmp_path), env=dict(os.environ), timeout=0.25)
    try:
        deadline = time.monotonic() + 5
        snapshot = supervisor.snapshot(job_id=job_id)
        while snapshot is not None and snapshot.status == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            snapshot = supervisor.snapshot(job_id=job_id)
        assert snapshot is not None and snapshot.status == "timeout"
        if marker.exists():
            pid = int(marker.read_text())
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        supervisor.close()
