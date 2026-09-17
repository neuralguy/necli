"""Run shell commands in background threads and deliver completion results

Constants:
    _MAX_OUTPUT_CHARS - Limits retained output for each background command

Objects:
    _event_loop - Stores the process-level event loop used for completion signals
    _finish_event - Stores the process-level completion event
    _jobs - Stores process-level background jobs by identifier
    _external_results - Stores process-level results produced outside shell jobs
    _external_running - Counts process-level work running outside shell jobs
    _lock - Protects process-level background state
    _counter - Generates process-level background job identifiers
    _observers - Stores callbacks notified about visible job lifecycle events
    _observers_lock - Protects the lifecycle observer registry
    _LIVE_SUPERVISORS - Tracks live run-scoped background supervisors
    DEFAULT_BACKGROUND_SUPERVISOR - Owns process-level background state access
    _CURRENT_SUPERVISOR - Stores the supervisor bound to the current execution context

Classes:
    _OutputBuffer - Retains bounded head and tail portions of command output
        __init__ - Creates an output buffer with the requested character limit
        write - Adds text while retaining bounded head and tail portions
        snapshot - Returns retained output within an optional live-view limit
    _Job - Stores mutable state for one background shell command and its source call
    BackgroundState - Stores mutable background task state for one supervisor
    BackgroundSupervisor - Owns background task state and its lifecycle
        __init__ - Creates empty background state and registers the supervisor as live
        signal_finish - Wakes the supervisor event loop or process-level event loop
        close - Cancels every job owned by the supervisor once

Functions:
    current_background_supervisor - Returns the bound supervisor or the process default
    _bound_state - Returns run-scoped state for a job or current execution context
    register_event_loop - Binds the completion event to an asynchronous event loop
    get_finish_event - Returns the completion event for the active background channel
    clear_finish_event - Clears a completion event when no deliverable result remains
    _signal_default_channel - Wakes the process-level completion channel safely
    add_job_observer - Registers a callback for visible job lifecycle events
    _notify_observers - Notifies registered callbacks about a visible job event
    _job_lock - Returns the lock that protects a job's mutable state
    has_pending_finished - Reports whether the active channel has an undelivered result
    any_pending_finished - Reports whether a live run-scoped supervisor has an undelivered result
    has_pending_finished_anywhere - Reports whether any background channel has an undelivered result
    has_running_work - Reports whether the active channel has running or undelivered work
    _notify_job_changed - Sends a changed job to the terminal background view
    _append_job_output - Adds decoded command output to a job buffer
    snapshot_job_output - Returns a thread-safe snapshot of retained job output
    _finalize_job_output - Moves buffered output into the final job output
    _stop_process - Stops a shell process and its descendants
    _run_job - Executes and monitors one background shell command
    start_background - Starts a shell command in a background thread
    request_job_cancel - Marks a job cancelled and asks its process to stop
    cancel_background_job - Requests cancellation of a specific job through its owning channel
    cancel_background - Requests cancellation of a job in the active channel
    register_external_work - Registers running work outside the shell job registry
    finish_external_work - Finishes external work without publishing a result
    publish_external_result - Publishes an external result to the active channel
    wait_background_result - Waits for a managed hidden job and returns its result
    _drain_locked - Collects undelivered results from one protected state store
    _detach_delivered - Detaches delivered jobs from the terminal background view
    drain_finished_results - Drains completed results from the active channel
    drain_finished_results_anywhere - Drains completed results from every background channel
    use_background_supervisor - Binds a supervisor during an execution context
"""

from __future__ import annotations

import asyncio
import codecs
import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from io import StringIO

from config.logger import logger
from tools.runtime.models import BackgroundTaskNotification, ToolResult

_MAX_OUTPUT_CHARS = 1_000_000


class _OutputBuffer:
    """Retain bounded head and tail portions of command output"""

    def __init__(self, limit: int) -> None:
        """Create an output buffer with the requested character limit"""
        self._limit = max(2, limit)
        self._head_limit = self._limit // 2
        self._tail_limit = self._limit - self._head_limit
        self._head = StringIO()
        self._tail: deque[str] = deque()
        self._tail_chars = 0
        self.total_chars = 0

    def write(self, text: str) -> None:
        """Add text while retaining bounded head and tail portions"""

        if not text:
            return

        self.total_chars += len(text)
        head_remaining = self._head_limit - self._head.tell()

        if head_remaining > 0:
            self._head.write(text[:head_remaining])
            text = text[head_remaining:]

        if not text:
            return

        self._tail.append(text)
        self._tail_chars += len(text)

        while self._tail_chars > self._tail_limit and self._tail:
            excess = self._tail_chars - self._tail_limit
            first = self._tail[0]

            if len(first) <= excess:
                self._tail.popleft()
                self._tail_chars -= len(first)
            else:
                self._tail[0] = first[excess:]
                self._tail_chars -= excess

        return None

    def snapshot(self, max_chars: int | None = None) -> str:
        """Return retained output within an optional live-view limit"""
        head = self._head.getvalue()
        tail = "".join(self._tail)

        if self.total_chars <= self._limit:
            text = head + tail
        else:
            skipped = self.total_chars - len(head) - len(tail)
            text = head + f"\n... [{skipped} chars skipped] ...\n" + tail

        if max_chars is None or len(text) <= max_chars:
            return text

        skipped = len(text) - max_chars
        return f"... [{skipped} earlier chars hidden in live view] ...\n" + text[-max_chars:]


@dataclass
class _Job:
    """Store mutable state for one background shell command"""

    id: str
    command: str
    cwd: str
    source_tool_call_id: str
    status: str = "running"
    output: str = ""
    exit_code: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    delivered: bool = False
    revision: int = 0
    process: subprocess.Popen | None = field(default=None, repr=False)
    cancel_requested: bool = False
    deliver_result: bool = True
    visible: bool = True
    timeout: float = 3600
    process_ready: threading.Event = field(default_factory=threading.Event, repr=False)
    output_buffer: _OutputBuffer = field(
        default_factory=lambda: _OutputBuffer(_MAX_OUTPUT_CHARS),
        repr=False,
    )
    supervisor: BackgroundSupervisor | None = field(default=None, repr=False)


@dataclass(slots=True)
class BackgroundState:
    """Store mutable background task state for one supervisor"""

    jobs: dict[str, _Job] = field(default_factory=dict)
    external_results: list[ToolResult] = field(default_factory=list)
    external_running: int = 0
    event_loop: asyncio.AbstractEventLoop | None = None
    finish_event: asyncio.Event | None = None
    counter: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


_jobs: dict[str, _Job] = {}
_external_results: list[ToolResult] = []
_external_running = 0
_lock = threading.Lock()
_counter = 0
_observers: list = []
_observers_lock = threading.Lock()
_event_loop: asyncio.AbstractEventLoop | None = None
_finish_event: asyncio.Event | None = None
_LIVE_SUPERVISORS: weakref.WeakSet[BackgroundSupervisor] = weakref.WeakSet()


class BackgroundSupervisor:
    """Own background task state and its lifecycle"""

    def __init__(self) -> None:
        """Create empty background state and register the supervisor as live"""
        self.state = BackgroundState()
        self._closed = False
        _LIVE_SUPERVISORS.add(self)

    def signal_finish(self) -> None:
        """Wake the supervisor event loop or process-level event loop"""
        loop = self.state.event_loop
        event = self.state.finish_event

        if loop is not None and event is not None:
            loop.call_soon_threadsafe(event.set)
            return

        _signal_default_channel()
        return None

    def close(self) -> None:
        """Cancel every job owned by the supervisor once"""

        if self._closed:
            return

        self._closed = True
        lock = self.state.lock

        with lock:
            owned = tuple(self.state.jobs.values())

        for job in owned:
            request_job_cancel(job=job, lock=lock)

        return None


DEFAULT_BACKGROUND_SUPERVISOR = BackgroundSupervisor()
_CURRENT_SUPERVISOR: ContextVar[BackgroundSupervisor | None] = ContextVar(
    "background_supervisor",
    default=None,
)


def current_background_supervisor() -> BackgroundSupervisor:
    """Return the bound supervisor or the process default"""
    supervisor = _CURRENT_SUPERVISOR.get()

    if supervisor is not None:
        return supervisor

    return DEFAULT_BACKGROUND_SUPERVISOR


def _bound_state(job=None):
    """Return run-scoped state for a job or current execution context"""
    supervisor = getattr(job, "supervisor", None)

    if supervisor is None:
        supervisor = current_background_supervisor()

    if supervisor is DEFAULT_BACKGROUND_SUPERVISOR:
        return None

    return supervisor.state


def register_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Bind the completion event to an asynchronous event loop"""
    state = _bound_state()

    if state is not None:
        state.event_loop = loop
        state.finish_event = asyncio.Event()
        return

    global _event_loop, _finish_event
    _event_loop = loop
    _finish_event = asyncio.Event()
    return None


def get_finish_event() -> asyncio.Event | None:
    """Return the completion event for the active background channel"""
    state = _bound_state()

    if state is not None:
        return state.finish_event

    return _finish_event


def clear_finish_event(*, force: bool = False) -> None:
    """Clear a completion event when no deliverable result remains"""
    state = _bound_state()

    if state is not None:
        event = state.finish_event
        jobs = state.jobs
        external_results = state.external_results
        lock = state.lock
    else:
        event = _finish_event
        jobs = _jobs
        external_results = _external_results
        lock = _lock

    if event is None:
        return

    with lock:
        has_finished_job = any(
            job.status != "running" and not job.delivered for job in jobs.values()
        )

        if force or not (external_results or has_finished_job):
            event.clear()

    return None


def _signal_default_channel() -> None:
    """Wake the process-level completion channel safely"""
    loop = _event_loop
    event = _finish_event

    if loop is None or event is None:
        return

    try:
        loop.call_soon_threadsafe(event.set)
    except Exception:
        logger.debug("background: default channel signal failed", exc_info=True)

    return None


def add_job_observer(callback) -> None:
    """Register a callback for visible job lifecycle events"""

    with _observers_lock:
        if callback not in _observers:
            _observers.append(callback)

    return None


def _notify_observers(job: _Job, event: str) -> None:
    """Notify registered callbacks about a visible job event"""

    with _observers_lock:
        observers = list(_observers)

    for callback in observers:
        try:
            callback(job, event)
        except Exception:
            logger.debug("background observer failed", exc_info=True)

    return None


def _job_lock(job: _Job):
    """Return the lock that protects a job's mutable state"""
    supervisor = getattr(job, "supervisor", None)

    if supervisor is not None and supervisor is not DEFAULT_BACKGROUND_SUPERVISOR:
        return supervisor.state.lock

    return _lock


def has_pending_finished() -> bool:
    """Report whether the active channel has an undelivered result"""
    state = _bound_state()

    if state is not None:
        jobs = state.jobs
        external_results = state.external_results
        lock = state.lock
    else:
        jobs = _jobs
        external_results = _external_results
        lock = _lock

    with lock:
        return bool(external_results) or any(
            job.status != "running" and not job.delivered for job in jobs.values()
        )


def any_pending_finished() -> bool:
    """Report whether a live run-scoped supervisor has an undelivered result"""

    for supervisor in list(_LIVE_SUPERVISORS):
        if supervisor is DEFAULT_BACKGROUND_SUPERVISOR:
            continue

        state = supervisor.state

        with state.lock:
            has_finished_job = any(
                job.status != "running" and not job.delivered
                for job in state.jobs.values()
            )

            if state.external_results or has_finished_job:
                return True

    return False


def has_pending_finished_anywhere() -> bool:
    """Report whether any background channel has an undelivered result"""
    return has_pending_finished() or any_pending_finished()


def has_running_work() -> bool:
    """Report whether the active channel has running or undelivered work"""
    state = _bound_state()

    if state is not None:
        jobs = state.jobs
        external_results = state.external_results
        external_running = state.external_running
        lock = state.lock
    else:
        jobs = _jobs
        external_results = _external_results
        external_running = _external_running
        lock = _lock

    with lock:
        return (
            external_running > 0
            or bool(external_results)
            or any(job.status == "running" or not job.delivered for job in jobs.values())
        )


def _notify_job_changed(job: _Job) -> None:
    """Send a changed job to the terminal background view"""

    try:
        from ui.agent.background_view import update_background_job

        update_background_job(job)
    except Exception:
        logger.debug("background UI update failed", exc_info=True)

    return None


def _append_job_output(job: _Job, text: str, *, stderr: bool = False) -> None:
    """Add decoded command output to a job buffer"""

    if not text:
        return

    if stderr:
        chunk = f"[stderr] {text}"
    else:
        chunk = text

    with _job_lock(job=job):
        job.output_buffer.write(text=chunk)
        job.revision += 1

    return None


def snapshot_job_output(job: _Job, max_chars: int | None = None) -> str:
    """Return a thread-safe snapshot of retained job output"""

    with _job_lock(job=job):
        output_buffer = getattr(job, "output_buffer", None)

        if output_buffer is not None:
            buffered = output_buffer.snapshot(max_chars=max_chars)
        else:
            buffered = ""

        output = getattr(job, "output", "") or ""

        if not output:
            return buffered

        combined = output + buffered

        if max_chars is None or len(combined) <= max_chars:
            return combined

        skipped = len(combined) - max_chars
        return f"... [{skipped} earlier chars hidden in live view] ...\n" + combined[-max_chars:]


def _finalize_job_output(job: _Job) -> None:
    """Move buffered output into the final job output"""
    job.output += job.output_buffer.snapshot()
    job.output_buffer = _OutputBuffer(_MAX_OUTPUT_CHARS)
    return None


def _stop_process(process: subprocess.Popen, *, force: bool = False) -> None:
    """Stop a shell process and its descendants"""

    try:
        if sys.platform != "win32":
            if force:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                os.killpg(process.pid, signal.SIGTERM)
        elif force:
            process.kill()
        else:
            process.terminate()
    except (ProcessLookupError, OSError):
        pass

    return None


def _run_job(job: _Job, cwd: str, env: dict) -> None:
    """Execute and monitor one background shell command"""
    child_env = dict(env)
    child_env["PYTHONUNBUFFERED"] = "1"
    run_kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": False,
        "bufsize": 0,
        "cwd": cwd,
        "env": child_env,
    }

    if sys.platform != "win32":
        run_kwargs["executable"] = "/bin/bash"
        run_kwargs["start_new_session"] = True

    try:
        process = subprocess.Popen(job.command, shell=True, **run_kwargs)

        with _job_lock(job=job):
            job.process = process

        readers = []

        for pipe, is_stderr in ((process.stdout, False), (process.stderr, True)):
            if pipe is None:
                continue

            def _read(stream=pipe, err=is_stderr, job_ref=job):
                """Decode one process pipe and append its output to the job"""
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

                try:
                    while True:
                        chunk = os.read(stream.fileno(), 64 * 1024)

                        if not chunk:
                            break

                        text = decoder.decode(chunk)

                        if text:
                            _append_job_output(job=job_ref, text=text, stderr=err)

                    tail = decoder.decode(b"", final=True)

                    if tail:
                        _append_job_output(job=job_ref, text=tail, stderr=err)
                except (OSError, ValueError):
                    pass
                finally:
                    try:
                        stream.close()
                    except OSError:
                        pass

                return None

            reader = threading.Thread(
                target=_read,
                daemon=True,
                name=f"necli-bg-reader-{job.id}",
            )
            reader.start()
            readers.append(reader)

        job.process_ready.set()
        deadline = time.monotonic() + job.timeout
        timed_out = False
        cancel_sent_at: float | None = None

        while process.poll() is None:
            with _job_lock(job=job):
                cancel_requested = job.cancel_requested

            if cancel_requested:
                if cancel_sent_at is None:
                    cancel_sent_at = time.monotonic()
                    _stop_process(process=process)
                elif time.monotonic() - cancel_sent_at >= 2:
                    _stop_process(process=process, force=True)

            if time.monotonic() >= deadline:
                timed_out = True
                _stop_process(process=process)

                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    _stop_process(process=process, force=True)

                break

            time.sleep(0.05)

        exit_code = process.wait()

        for reader in readers:
            reader.join(timeout=1)

        with _job_lock(job=job):
            job.process = None
            _finalize_job_output(job=job)

            if not job.output:
                job.output = "(no output)"

            cancelled = job.cancel_requested

            if cancelled:
                job.exit_code = 130
            elif timed_out:
                job.exit_code = -1
            else:
                job.exit_code = exit_code

            if cancelled:
                job.status = "cancelled"
            elif timed_out:
                job.status = "timeout"
            elif exit_code == 0:
                job.status = "done"
            else:
                job.status = "error"

            job.finished_at = time.monotonic()
            job.revision += 1

        logger.info(
            f"background job {job.id} done: exit={job.exit_code} out_len={len(job.output)}"
        )
    except Exception as error:
        job.process_ready.set()

        with _job_lock(job=job):
            job.process = None
            _finalize_job_output(job=job)
            error_text = f"Error: {error}"

            if job.output:
                job.output = f"{job.output}\n{error_text}"
            else:
                job.output = error_text

            if job.cancel_requested:
                job.exit_code = 130
                job.status = "cancelled"
            else:
                job.exit_code = -1
                job.status = "error"

            job.finished_at = time.monotonic()
            job.revision += 1

        logger.opt(exception=True).warning(f"background job {job.id} crashed: {error}")
    finally:
        _notify_job_changed(job=job)

        if job.visible:
            _notify_observers(job=job, event="finished")

        if job.deliver_result:
            supervisor = getattr(job, "supervisor", None)

            if supervisor is not None and supervisor is not DEFAULT_BACKGROUND_SUPERVISOR:
                try:
                    supervisor.signal_finish()
                except Exception:
                    logger.debug("background: supervisor signal failed", exc_info=True)
            else:
                current_background_supervisor().signal_finish()

    return None


def start_background(
    command: str,
    cwd: str,
    env: dict,
    *,
    source_tool_call_id: str = "",
    visible: bool = True,
    deliver_result: bool = True,
    timeout: float = 3600,
) -> str:
    """Start a shell command in a background thread"""
    supervisor = current_background_supervisor()
    state = _bound_state()

    if state is None:
        global _counter
        lock = _lock
        jobs = _jobs

        with lock:
            _counter += 1
            counter = _counter
    else:
        lock = state.lock
        jobs = state.jobs

        with lock:
            state.counter += 1
            counter = state.counter

    job_id = f"bg-{counter}"
    job = _Job(
        id=job_id,
        command=command,
        cwd=cwd,
        source_tool_call_id=source_tool_call_id,
        delivered=not deliver_result,
        deliver_result=deliver_result,
        visible=visible,
        timeout=timeout,
        supervisor=supervisor,
    )

    with lock:
        jobs[job_id] = job

    if visible:
        try:
            from ui.agent.background_view import attach_background_job

            attach_background_job(job)
        except Exception:
            logger.debug("background UI attach failed", exc_info=True)

        _notify_observers(job=job, event="started")

    thread = threading.Thread(
        target=_run_job,
        args=(job, cwd, dict(env)),
        daemon=True,
        name=f"necli-bg-{job_id}",
    )
    thread.start()
    logger.info(f"background job {job_id} started: {command[:300]!r} (cwd={cwd})")
    return job_id


def request_job_cancel(job, lock) -> bool:
    """Mark a job cancelled and ask its process to stop"""

    with lock:
        if job.status != "running":
            return False

        job.cancel_requested = True
        job.revision += 1
        process = job.process

    if process is not None:
        _stop_process(process=process)

    _notify_job_changed(job=job)
    return True


def cancel_background_job(job: _Job) -> bool:
    """Request cancellation of a specific job through its owning channel"""
    state = _bound_state(job=job)

    if state is not None:
        lock = state.lock
    else:
        lock = _lock

    return request_job_cancel(job=job, lock=lock)


def cancel_background(job_id: str) -> bool:
    """Request cancellation of a job in the active channel"""
    state = _bound_state()

    if state is not None:
        jobs = state.jobs
        lock = state.lock
    else:
        jobs = _jobs
        lock = _lock

    with lock:
        job = jobs.get(job_id)

    if job is None:
        return False

    return request_job_cancel(job=job, lock=lock)


def register_external_work() -> None:
    """Register running work outside the shell job registry"""
    state = _bound_state()

    if state is not None:
        with state.lock:
            state.external_running += 1

        return

    global _external_running

    with _lock:
        _external_running += 1

    return None


def finish_external_work() -> None:
    """Finish external work without publishing a result"""
    state = _bound_state()

    if state is not None:
        with state.lock:
            state.external_running = max(0, state.external_running - 1)

        return

    global _external_running

    with _lock:
        _external_running = max(0, _external_running - 1)

    return None


def publish_external_result(result: ToolResult) -> None:
    """Publish an external result to the active channel"""
    state = _bound_state()

    if state is not None:
        with state.lock:
            state.external_results.append(result)
            state.external_running = max(0, state.external_running - 1)

        current_background_supervisor().signal_finish()
        return

    global _external_running

    with _lock:
        _external_results.append(result)
        _external_running = max(0, _external_running - 1)

    current_background_supervisor().signal_finish()
    return None


def wait_background_result(job_id: str) -> ToolResult:
    """Wait for a managed hidden job and return its result"""
    state = _bound_state()

    if state is not None:
        jobs = state.jobs
        lock = state.lock
    else:
        jobs = _jobs
        lock = _lock

    while True:
        with lock:
            job = jobs.get(job_id)

            if job is None:
                return ToolResult(
                    name="shell",
                    status="error",
                    output="Background job disappeared.",
                    exit_code=-1,
                )

            if job.status != "running":
                jobs.pop(job_id, None)

                if job.status == "done":
                    status = "ok"
                else:
                    status = "error"

                output = job.output

                if job.status == "cancelled":
                    output = f"[cancelled by user]\n{output}"

                return ToolResult(
                    name="shell",
                    status=status,
                    output=output,
                    exit_code=job.exit_code,
                    command=job.command,
                )

        time.sleep(0.05)


def _drain_locked(jobs, external_results, lock):
    """Collect undelivered results from one protected state store"""
    out: list[ToolResult | BackgroundTaskNotification] = []
    delivered_ids: list[str] = []

    with lock:
        if external_results:
            out.extend(external_results)
            external_results.clear()

        for job in jobs.values():
            if job.status == "running" or job.delivered:
                continue

            job.delivered = True
            delivered_ids.append(job.id)
            elapsed = max(0.0, job.finished_at - job.started_at)

            if job.status == "done":
                state_word = "completed"
            elif job.status == "cancelled":
                state_word = "cancelled"
            elif job.status == "timeout":
                state_word = "timed_out"
            else:
                state_word = "failed"

            out.append(
                BackgroundTaskNotification(
                    task_id=job.id,
                    source_tool_call_id=job.source_tool_call_id,
                    status=state_word,
                    exit_code=job.exit_code,
                    elapsed_seconds=elapsed,
                    command=job.command,
                    cwd=job.cwd,
                    output=job.output,
                )
            )

        for job_id in delivered_ids:
            jobs.pop(job_id, None)

    return out, delivered_ids


def _detach_delivered(delivered_ids: list[str]) -> None:
    """Detach delivered jobs from the terminal background view"""

    try:
        from ui.agent.background_view import detach_background_job

        for job_id in delivered_ids:
            detach_background_job(job_id)
    except Exception:
        logger.debug("background UI detach failed", exc_info=True)

    return None


def drain_finished_results() -> list[ToolResult | BackgroundTaskNotification]:
    """Drain completed results from the active channel"""
    state = _bound_state()

    if state is not None:
        jobs = state.jobs
        external_results = state.external_results
        lock = state.lock
    else:
        jobs = _jobs
        external_results = _external_results
        lock = _lock

    out, delivered_ids = _drain_locked(
        jobs=jobs,
        external_results=external_results,
        lock=lock,
    )
    _detach_delivered(delivered_ids=delivered_ids)

    if out:
        logger.info(f"background drain: delivering {len(out)} finished job(s)")

    return out


def drain_finished_results_anywhere() -> list[ToolResult | BackgroundTaskNotification]:
    """Drain completed results from every background channel"""
    results: list[ToolResult | BackgroundTaskNotification] = []
    detached: list[str] = []
    out, identifiers = _drain_locked(
        jobs=_jobs,
        external_results=_external_results,
        lock=_lock,
    )
    results.extend(out)
    detached.extend(identifiers)

    for supervisor in list(_LIVE_SUPERVISORS):
        if supervisor is DEFAULT_BACKGROUND_SUPERVISOR:
            continue

        state = supervisor.state
        out, identifiers = _drain_locked(
            jobs=state.jobs,
            external_results=state.external_results,
            lock=state.lock,
        )
        results.extend(out)
        detached.extend(identifiers)

    _detach_delivered(delivered_ids=detached)

    if results:
        logger.info(f"background drain: delivering {len(results)} finished job(s)")

    return results


@contextmanager
def use_background_supervisor(
    supervisor: BackgroundSupervisor,
) -> Generator[BackgroundSupervisor, None, None]:
    """Bind a supervisor during an execution context"""
    token = _CURRENT_SUPERVISOR.set(supervisor)

    try:
        yield supervisor
    finally:
        _CURRENT_SUPERVISOR.reset(token)
