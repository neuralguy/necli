import threading

import pytest

from necli.core.models.events import BackgroundJobProgress

from necli.infrastructure.tools.runtime import background
from necli.infrastructure.tools.runtime.background import _OutputBuffer
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.result_cache import ResultCache


def test_cancellation_tracks_only_bound_job():
    """Check cancellation before binding and matching clear"""
    calls = []

    class Processes:
        """Record job cancellation requests"""

        def cancel_background(self, *, job_id):
            """Record the explicitly selected job"""
            calls.append(job_id)
            return True

    scope = CancellationScope(processes=Processes())
    scope.cancel()
    scope.bind_job(job_id="first")
    scope.clear_job(job_id="other")
    scope.cancel()
    scope.clear_job(job_id="first")
    scope.cancel()
    assert calls == ["first", "first"]


def test_result_cache_deduplicates_isolates_and_evicts():
    """Check independent content caches and retention"""
    first = ResultCache()
    second = ResultCache()
    result_id = first.store(text="full output")
    assert first.get(result_id=result_id) == "full output"
    assert second.get(result_id=result_id) is None
    assert first.store(text="full output") == result_id

    for index in range(200):
        first.store(text=f"output {index}")

    assert first.size() == 200
    assert first.get(result_id=result_id) is None


def test_bounded_output_keeps_head_and_tail():
    """Check retained process output boundaries and truncation accounting"""
    buffer = _OutputBuffer(limit=10)
    buffer.write(text="abcdefghij")
    assert buffer.snapshot() == "abcdefghij"
    buffer.write(text="klmnop")
    assert buffer.snapshot().startswith("abcde")
    assert buffer.snapshot().endswith("lmnop")
    assert buffer.snapshot(max_chars=3).endswith("nop")


@pytest.mark.parametrize("close_path", ["sink", "observer", "concurrent"])
@pytest.mark.parametrize("deliver_result", [True, False])
def test_close_during_started_delivery(monkeypatch, tmp_path, close_path, deliver_result):
    """Check cancelled results and ordered events without launching a worker"""
    events = []
    lifecycle = []
    started = threading.Event()
    closed = threading.Event()
    results = []
    errors = []

    class Sink:
        """Record events and close the owner during started delivery"""

        def emit(self, *, event):
            """Apply the selected shutdown path before start delivery returns"""
            events.append(event)

            if event.kind == "started":
                if close_path == "sink":
                    owner.close()
                elif close_path == "concurrent":
                    started.set()
                    assert closed.wait(timeout=2)

    def observe(snapshot, kind):
        """Record lifecycle order and optionally close during observation"""
        lifecycle.append((snapshot, kind))

        if kind == "started" and close_path == "observer":
            owner.close()

    def reject_launch(*args, **kwargs):
        """Reject any worker or subprocess launch after shutdown"""
        raise AssertionError("Unexpected launch")

    def start():
        """Capture the start result or exception for concurrent shutdown"""
        try:
            results.append(
                owner.start_background(
                    command="true",
                    cwd=str(tmp_path),
                    env={},
                    source_tool_call_id="call",
                    deliver_result=deliver_result,
                )
            )
        except BaseException as error:
            errors.append(error)

    owner = background.BackgroundSupervisor(event_sink=Sink())
    owner.add_job_observer(callback=observe)
    starter = threading.Thread(target=start)
    monkeypatch.setattr(target=background.subprocess, name="Popen", value=reject_launch)

    if close_path == "concurrent":
        starter.start()
        assert started.wait(timeout=2)
        monkeypatch.setattr(target=background.threading.Thread, name="start", value=reject_launch)
        owner.close()
        closed.set()
        starter.join(timeout=2)
        assert not starter.is_alive()
    else:
        monkeypatch.setattr(target=background.threading.Thread, name="start", value=reject_launch)
        start()

    assert errors == []
    assert results == ["bg-1"]
    assert [event.kind for event in events] == ["started", "updated"]
    assert [kind for _, kind in lifecycle] == ["started", "finished"]
    snapshot = owner.snapshot(job_id=results[0])
    assert snapshot.status == "cancelled"
    assert snapshot.cancel_requested
    assert snapshot.exit_code == 130
    assert snapshot.revision > events[0].job.revision
    owner.close()

    if deliver_result:
        batch = owner.drain()
        assert len(batch) == 1
        assert batch[0].task_id == results[0]
        assert batch[0].source_tool_call_id == "call"
        assert batch[0].status == "cancelled"
        assert batch[0].exit_code == 130
    else:
        result = owner.wait_background_result(job_id=results[0])
        assert result.status == "error"
        assert result.exit_code == 130

    assert events[-1].kind == "detached"
    assert owner.drain() == []
    assert not owner.running()

    with pytest.raises(RuntimeError, match="closed"):
        owner.start_background(command="true", cwd=str(tmp_path), env={})


def test_close_before_process_launch(monkeypatch, tmp_path):
    """Check that a launched worker cannot spawn a process after owner closure"""
    release = threading.Event()
    worker_ready = threading.Event()
    closing = threading.Event()
    events = []
    run_job = background.BackgroundSupervisor._run_job

    class Sink:
        """Record cancellation after the owner becomes closed"""

        def emit(self, *, event):
            """Release the worker only after shutdown requests cancellation"""
            events.append(event)

            if event.job.cancel_requested:
                closing.set()
                release.set()

    def delayed_run(self, *, job, env, argv):
        """Hold the actual worker before its process launch boundary"""
        worker_ready.set()
        assert release.wait(timeout=2)
        run_job(self, job=job, env=env, argv=argv)

    def reject_process(*args, **kwargs):
        """Reject process creation once shutdown has won the owner lock"""
        raise AssertionError("Unexpected process launch")

    owner = background.BackgroundSupervisor(event_sink=Sink())
    monkeypatch.setattr(target=background.BackgroundSupervisor, name="_run_job", value=delayed_run)
    monkeypatch.setattr(target=background.subprocess, name="Popen", value=reject_process)
    job_id = owner.start_background(command="true", cwd=str(tmp_path), env={})
    assert worker_ready.wait(timeout=2)
    owner.close()
    assert closing.is_set()
    snapshot = owner.snapshot(job_id=job_id)
    assert snapshot.status == "cancelled"
    assert snapshot.exit_code == 130
    assert "Unexpected process launch" not in snapshot.output
    assert owner.drain() == []
    assert not owner.has_pending_finished()
    started, progress, finished = events
    assert started.kind == "started"
    assert isinstance(progress, BackgroundJobProgress)
    assert progress.job.cancel_requested
    assert finished.kind == "updated"
    assert finished.job.status == "cancelled"
    assert not owner.running()
