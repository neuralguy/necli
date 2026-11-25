from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux PTY required")


def _find_child_processes(command: str) -> set[int]:
    """Find only test-marked processes, not unrelated shell processes."""
    found = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode(errors="ignore")
        except (OSError, PermissionError):
            continue
        # proc scanning process may appear with command in test-runner arguments;
        # require the sleep executable itself.
        if raw.strip().startswith("sleep ") and command in raw:
            found.add(int(entry.name))
    return found


def test_double_ctrl_c_kills_foreground_shell_and_next_turn_still_works(tmp_path):
    marker = "47.321"
    assert not _find_child_processes(marker), "test marker collided with an existing process"

    def responder(payload):
        if "NEXT_AFTER_HARD_CANCEL_96" in json.dumps(payload):
            return "AFTER_CANCEL_96", []
        if any(item.get("role") == "tool" for item in payload["messages"]):
            return "LONG_COMMAND_FINISHED_96", []
        return "", [("shell", {"command": f"sleep {marker}"})]

    rig = TerminalRig(tmp_path, responder).start()
    try:
        rig.send("run the slow shell tool")
        rig.until(lambda: bool(_find_child_processes(marker)), timeout=18)
        active_pids = _find_child_processes(marker)
        assert active_pids
        # The first Ctrl+C is a soft request; the second must cancel the owned
        # shell group (and prevent the command from running to completion).
        os.write(rig.master, b"\x03")
        time.sleep(0.15)
        os.write(rig.master, b"\x03")
        rig.until(lambda: not (_find_child_processes(marker) & active_pids), timeout=9)
        rig.send("NEXT_AFTER_HARD_CANCEL_96")
        rig.until(lambda: b"AFTER_CANCEL_96" in rig.output, timeout=17)
        assert b"LONG_COMMAND_FINISHED_96" not in rig.output
    finally:
        rig.close()
        # Never leave test-marked child processes behind on assertion failure.
        for pid in _find_child_processes(marker):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_cancel_terminated_shell_with_inherited_stdout_pipe_finishes_promptly(tmp_path):
    """A detached descendant cannot leave the shell tool stuck after cancellation.

    `sh -c 'sleep N &'` exits immediately while sleep inherits stdout/stderr.
    A naive wait for reader threads blocks until the descendant closes its pipe,
    even when the owning shell has exited and cancellation was requested.
    """
    from necli.core.ports.events import NullEventSink
    from necli.infrastructure.tools.runtime.background import BackgroundSupervisor

    owner = BackgroundSupervisor(event_sink=NullEventSink())
    job_id = owner.start_background(
        command="sleep 37.4321 &",
        cwd=str(tmp_path),
        env=dict(os.environ),
        visible=False,
        deliver_result=False,
        timeout=20,
    )
    try:
        # Wait for the shell to have exited while its stdout pipe is held open
        # by the descendant. This is an actual OS process, not a mocked call.
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with owner._lock:
                job = owner._jobs[job_id]
                proc = job.process
            if proc is not None and proc.poll() is not None:
                break
            time.sleep(0.03)
        else:
            pytest.fail("shell did not exit in time")
        assert owner.cancel_background(job_id=job_id)
        assert job.finished.wait(3), "cancellation stuck joining stdout reader after shell exit"
        result = owner.wait_background_result(job_id=job_id)
        assert result.status == "error"
        assert "cancelled by user" in result.output
    finally:
        with owner._lock:
            job = owner._jobs.get(job_id)
            proc = job.process if job is not None else None
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        owner.close()


def test_inherited_pipe_respects_timeout_after_shell_has_exited(tmp_path):
    """Deadline must also cover pipe draining, not just parent lifetime."""
    from necli.core.ports.events import NullEventSink
    from necli.infrastructure.tools.runtime.background import BackgroundSupervisor

    owner = BackgroundSupervisor(event_sink=NullEventSink())
    started = time.monotonic()
    job_id = owner.start_background(
        command="sleep 39.4321 &",
        cwd=str(tmp_path),
        env=dict(os.environ),
        visible=False,
        deliver_result=False,
        timeout=0.3,
    )
    try:
        with owner._lock:
            job = owner._jobs[job_id]
        assert job.finished.wait(3), "deadline not enforced on inherited pipes"
        result = owner.wait_background_result(job_id=job_id)
        assert result.status == "error" and result.exit_code == -1
        assert "timed out" in result.output.lower(), result.output
        assert time.monotonic() - started < 3
    finally:
        owner.close()


def test_late_pipe_data_cannot_resurrect_detached_job(tmp_path):
    """Late output must not notify the UI after the supervisor delivered a job."""
    from necli.infrastructure.tools.runtime.background import BackgroundSupervisor

    seen = []

    class Sink:
        def emit(self, *, event):
            seen.append(event)

    owner = BackgroundSupervisor(event_sink=Sink())
    try:
        job_id = owner.start_background(
            command="echo finished96", cwd=str(tmp_path), env=dict(os.environ)
        )
        with owner._lock:
            job = owner._jobs[job_id]
        assert job.finished.wait(5)
        assert owner.drain()
        count = len(seen)
        owner._append_output(job=job, text="late96", stderr=False)
        assert len(seen) == count
        assert "late96" not in job.buffer.snapshot()
    finally:
        owner.close()
