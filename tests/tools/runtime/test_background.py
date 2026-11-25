import asyncio
import os
import shlex
import signal
import sys
import threading
import time
from dataclasses import FrozenInstanceError

import pytest

from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.events import BackgroundJobEvent, BackgroundJobProgress
from necli.core.models.tools import ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor, _OutputBuffer


@pytest.fixture
def supervisor():
    """Create and close one isolated process owner"""
    owner = BackgroundSupervisor(event_sink=NullEventSink())

    try:
        yield owner
    finally:
        owner.close()


def _drain_one(*, supervisor, timeout=10):
    """Wait for one owned completion batch"""
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        batch = supervisor.drain()

        if batch:
            return batch

        time.sleep(0.01)

    raise AssertionError("Owned completion was not delivered")


@pytest.mark.parametrize(
    "command,status,exit_code",
    [("echo done-marker", "completed", 0), ("echo failed-marker; exit 3", "failed", 3)],
)
def test_process_completion(supervisor, tmp_path, command, status, exit_code):
    """Check successful and failed commands through actual process execution"""
    job_id = supervisor.start_background(
        command=command,
        cwd=str(tmp_path),
        env=dict(os.environ),
        source_tool_call_id="call",
        timeout=10,
    )
    result = _drain_one(supervisor=supervisor)[0]
    assert isinstance(result, BackgroundTaskNotification)
    assert result.task_id == job_id
    assert result.source_tool_call_id == "call"
    assert result.command == command
    assert result.cwd == str(tmp_path)
    assert result.status == status
    assert result.exit_code == exit_code
    assert "marker" in result.output
    assert supervisor.snapshot(job_id=job_id) is None
    assert supervisor.drain() == []
    assert not supervisor.running()


def test_timeout(supervisor, tmp_path):
    """Check real managed process timeout"""
    supervisor.start_background(
        command="sleep 30", cwd=str(tmp_path), env=dict(os.environ), timeout=0.1
    )
    result = _drain_one(supervisor=supervisor)[0]
    assert result.status == "timed_out"
    assert result.exit_code == -1


def test_cancel_and_close(supervisor, tmp_path):
    """Check cancellation and idempotent shutdown"""
    job_id = supervisor.start_background(
        command="sleep 30", cwd=str(tmp_path), env=dict(os.environ)
    )
    assert supervisor.cancel_background(job_id=job_id)
    supervisor.close()
    supervisor.close()
    assert supervisor.snapshot(job_id=job_id).status == "cancelled"
    assert supervisor.drain() == []
    assert not supervisor.has_pending_finished()
    assert not supervisor.running()
    assert not supervisor.cancel_background(job_id=job_id)

    with pytest.raises(RuntimeError, match="closed"):
        supervisor.start_background(command="true", cwd=str(tmp_path), env=dict(os.environ))


@pytest.mark.skipif(condition=os.name == "nt", reason="POSIX process signals required")
def test_cancel_kills_process_ignoring_sigterm(supervisor, tmp_path):
    """Force-stop a real process without waiting for the termination grace period"""
    job_id = supervisor.start_background(
        command="trap '' TERM; echo cancel-ready; sleep 30 & wait",
        cwd=str(tmp_path),
        env=dict(os.environ),
    )
    deadline = time.monotonic() + 5

    while "cancel-ready" not in supervisor.snapshot_job_output(job_id=job_id):
        assert time.monotonic() < deadline
        time.sleep(0.01)

    with supervisor._lock:
        job = supervisor._jobs[job_id]

    started = time.monotonic()
    assert supervisor.cancel_background(job_id=job_id)
    assert job.finished.wait(timeout=0.5)
    assert time.monotonic() - started < 0.5
    assert job.process_result == -9
    assert supervisor.snapshot(job_id=job_id).status == "cancelled"
    assert supervisor.drain() == []


@pytest.mark.skipif(condition=os.name == "nt", reason="POSIX process signals required")
@pytest.mark.parametrize("action", ["exit", "timeout", "cancel"])
def test_shell_exit_does_not_end_supervision_of_inherited_pipes(supervisor, tmp_path, action):
    """Keep both output channels under group supervision after the shell exits"""
    timeout = 5

    if action == "exit":
        command = "(sleep 0.25; printf 'late stdout'; printf 'late stderr' >&2) &"
    else:
        command = "sleep 30 &"

    if action == "timeout":
        timeout = 0.25

    job_id = supervisor.start_background(command=command, cwd=str(tmp_path), env=dict(os.environ), timeout=timeout)

    if action == "cancel":
        deadline = time.monotonic() + 2

        while True:
            with supervisor._lock:
                job = supervisor._jobs[job_id]

                if job.process_result is not None:
                    assert job.process_result == 0
                    assert job.open_pipes == 2
                    break

            assert time.monotonic() < deadline
            time.sleep(0.01)

        assert supervisor.cancel_background(job_id=job_id)
        assert job.finished.wait(timeout=0.5)
        assert supervisor.snapshot(job_id=job_id).status == "cancelled"
        assert supervisor.drain() == []
        return

    result, = _drain_one(supervisor=supervisor, timeout=2)

    if action == "exit":
        assert result.status == "completed"
        assert result.output in ("late stdout[stderr] late stderr", "[stderr] late stderrlate stdout")
    else:
        assert result.status == "timed_out"
        assert result.output == "Command timed out after 0.25s\n(no output)"

    assert supervisor.drain() == []


@pytest.mark.skipif(condition=os.name == "nt", reason="POSIX process signals required")
@pytest.mark.parametrize("command", ["trap '' TERM; exec sleep 30", "trap '' TERM; sleep 30 &"])
def test_timeout_escalates_for_shell_and_inherited_pipes(supervisor, tmp_path, command):
    """Escalate from TERM to KILL for either a live shell or its pipe owner"""
    supervisor.start_background(command=command, cwd=str(tmp_path), env=dict(os.environ), timeout=0.25)
    result, = _drain_one(supervisor=supervisor, timeout=5)
    assert result.status == "timed_out"
    assert 2.25 <= result.elapsed_seconds < 5
    assert result.output == "Command timed out after 0.25s\n(no output)"
    assert supervisor.drain() == []


@pytest.mark.skipif(condition=os.name == "nt", reason="POSIX process groups required")
def test_timeout_bounds_wait_for_pipe_outside_process_group(supervisor, tmp_path):
    """Finish even when a descendant outside the process group holds both pipes"""
    pid_file = tmp_path / "pipe-owner.pid"
    script = f"import pathlib, subprocess; p = subprocess.Popen(['sleep', '30'], start_new_session=True); pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
    supervisor.start_background(command=command, cwd=str(tmp_path), env=dict(os.environ), timeout=0.5)

    try:
        result, = _drain_one(supervisor=supervisor, timeout=7)
        assert result.status == "timed_out"
        assert result.output == "Command timed out after 0.5s\n(no output)"
        assert 4.5 <= result.elapsed_seconds < 7
        assert pid_file.is_file()
        assert supervisor.drain() == []
    finally:
        if pid_file.exists():
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_hidden_wait(supervisor, tmp_path):
    """Check hidden synchronous results and absent jobs"""
    events = []
    supervisor.bind_event_sink(
        event_sink=type("Sink", (), {"emit": lambda self, *, event: events.append(event)})()
    )
    job_id = supervisor.start_background(
        command="echo hidden",
        cwd=str(tmp_path),
        env=dict(os.environ),
        visible=False,
        deliver_result=False,
    )
    result = supervisor.wait_background_result(job_id=job_id)
    assert result.status == "ok"
    assert result.output.strip() == "hidden"
    assert events == []
    assert supervisor.drain() == []
    assert supervisor.wait_background_result(job_id="absent").status == "error"


def test_snapshots_observers_and_detach(supervisor, tmp_path):
    """Check immutable lifecycle facts and output revisions"""
    events = []
    lifecycle = []
    output_ready = threading.Event()

    class Sink:
        """Collect immutable facts from worker threads"""

        def emit(self, *, event):
            """Record facts and signal streamed output"""
            events.append(event)

            if isinstance(event, BackgroundJobProgress):
                output = supervisor.snapshot_job_output(job_id=event.job.id, max_chars=500)

                if "err-marker" in output and "live-marker" in output:
                    output_ready.set()

    def observe(snapshot, kind):
        """Record started and finished snapshots"""
        lifecycle.append((snapshot, kind))

    supervisor.bind_event_sink(event_sink=Sink())
    supervisor.add_job_observer(callback=observe)
    supervisor.add_job_observer(callback=observe)
    job_id = supervisor.start_background(
        command="echo live-marker; echo err-marker >&2; sleep 0.2",
        cwd=str(tmp_path),
        env=dict(os.environ),
    )
    assert output_ready.wait(timeout=5)
    snapshot = supervisor.snapshot(job_id=job_id)
    assert "err-marker" in snapshot.output
    assert "live-marker" in supervisor.snapshot_job_output(job_id=job_id, max_chars=500)

    with pytest.raises(FrozenInstanceError):
        snapshot.status = "changed"

    result = _drain_one(supervisor=supervisor)[0]
    assert result.status == "completed"
    assert [kind for _, kind in lifecycle] == ["started", "finished"]
    progress = [event for event in events if isinstance(event, BackgroundJobProgress)]
    assert progress
    assert all(not hasattr(event.job, "output") for event in progress)
    assert max(event.job.revision for event in progress) < events[-2].job.revision
    assert isinstance(events[-2], BackgroundJobEvent)
    assert events[-2].job.output == result.output
    assert events[0].kind == "started"
    assert events[-1].kind == "detached"
    assert events[-1].job.delivered
    assert events[-1].job.revision > events[0].job.revision


@pytest.mark.parametrize("limit", [0, 1, 9, 10, 72])
def test_bounded_output_preserves_markers_and_suffix(limit):
    """Compare bounded snapshots with slicing the full retained representation"""
    buffer = _OutputBuffer(limit=limit)
    raw = "éЖ🌍abcdefghijklmnopqrstuvwxyz"

    for start in range(0, len(raw), 3):
        buffer.write(text=raw[start:start + 3])

    full = raw

    if len(raw) > limit:
        head = limit // 2
        full = f"{raw[:head]}\n... [{len(raw) - limit} chars skipped] ...\n{raw[len(raw) - (limit - head):]}"

    assert buffer.snapshot() == full

    for budget in (-100, -3, 0, 1, 4, len(full) - 1, len(full), len(full) + 1):
        if len(full) > budget:
            assert buffer.snapshot(max_chars=budget) == f"... [{len(full) - budget} earlier chars hidden in live view] ...\n{full[-budget:]}"
        else:
            assert buffer.snapshot(max_chars=budget) == full


@pytest.mark.skipif(condition=os.name == "nt", reason="POSIX shell quoting required")
@pytest.mark.parametrize("visible", [False, True])
def test_noisy_utf8_process_retains_full_result_without_intermediate_snapshots(supervisor, tmp_path, monkeypatch, visible):
    """Exercise both decoded pipes and compare the result with the retained-output contract"""
    chunks = []
    snapshots = []
    write = _OutputBuffer.write
    snapshot = _OutputBuffer.snapshot

    def collect(buffer, *, text):
        """Record decoded chunks in the same order in which the owner retains them"""
        chunks.append(text)
        write(buffer, text=text)

    def track(buffer, *, max_chars=None):
        """Count buffers assembled by the process owner"""
        snapshots.append(max_chars)
        return snapshot(buffer, max_chars=max_chars)

    monkeypatch.setattr(_OutputBuffer, "write", collect)
    monkeypatch.setattr(_OutputBuffer, "snapshot", track)
    script = "import os; os.write(1, 'é🌍'.encode() * 340000); os.write(2, 'Ж界'.encode() * 290000)"
    job_id = supervisor.start_background(command=f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}", cwd=str(tmp_path), env=dict(os.environ), visible=visible)
    result, = _drain_one(supervisor=supervisor)
    raw = "".join(chunks)
    expected = f"{raw[:500_000]}\n... [{len(raw) - 1_000_000} chars skipped] ...\n{raw[-500_000:]}"
    assert "".join(chunk for chunk in chunks if not chunk.startswith("[stderr] ")) == "é🌍" * 340_000
    assert "".join(chunk.removeprefix("[stderr] ") for chunk in chunks if chunk.startswith("[stderr] ")) == "Ж界" * 290_000
    assert result.task_id == job_id
    assert result.output == expected
    assert snapshots == [None, None]
    assert supervisor.drain() == []


def test_owner_isolation(supervisor, tmp_path):
    """Check process and external result isolation"""
    other = BackgroundSupervisor(event_sink=NullEventSink())

    try:
        supervisor.start_background(command="echo owned", cwd=str(tmp_path), env=dict(os.environ))
        external = ToolResult(name="read", status="ok", output="external")
        other.register_external_work()
        assert other.running()
        other.publish_external_result(result=external)
        assert other.drain()[0] is external
        other.finish_external_work()
        assert not other.running()
        assert _drain_one(supervisor=supervisor)[0].output.strip() == "owned"
        assert other.drain() == []
    finally:
        other.close()


@pytest.mark.asyncio
async def test_cancellation_does_not_wake_agent(supervisor, tmp_path):
    """Check real process cancellation preserves UI state without a completion event"""
    supervisor.register_event_loop(loop=asyncio.get_running_loop())
    event = supervisor.get_finish_event()
    job_id = supervisor.start_background(
        command="sleep 30", cwd=str(tmp_path), env=dict(os.environ)
    )
    assert supervisor.cancel_background(job_id=job_id)
    await asyncio.to_thread(supervisor.close)
    await asyncio.sleep(delay=0)
    assert supervisor.snapshot(job_id=job_id).status == "cancelled"
    assert not event.is_set()
    assert not supervisor.has_pending_finished()
    assert not supervisor.running()
    assert supervisor.drain() == []
    assert supervisor.consume_interruptions() == (
        f"[Background task interrupted by user: {job_id}]\nCommand: sleep 30",
    )
    assert supervisor.consume_interruptions() == ()


def test_switching_conversations_discards_interruption_markers(supervisor):
    """Keep cancellation notices out of another conversation"""
    supervisor.record_interruption(message="[Subagent interrupted by user: old-run, worker 1]")
    supervisor.discard_delivery()
    assert supervisor.consume_interruptions() == ()


@pytest.mark.asyncio
async def test_completion_wakeup(supervisor, tmp_path):
    """Check retained notifications on the bound loop"""
    external = ToolResult(name="read", status="ok", output="pending")
    supervisor.publish_external_result(result=external)
    supervisor.register_event_loop(loop=asyncio.get_running_loop())
    event = supervisor.get_finish_event()
    await asyncio.wait_for(fut=event.wait(), timeout=5)
    supervisor.clear_finish_event()
    assert event.is_set()
    assert supervisor.drain()[0] is external
    supervisor.clear_finish_event()
    assert not event.is_set()
    supervisor.start_background(command="echo wakeup", cwd=str(tmp_path), env=dict(os.environ))
    await asyncio.wait_for(fut=event.wait(), timeout=5)
    assert supervisor.has_pending_finished()
    assert supervisor.drain()[0].status == "completed"
