from __future__ import annotations

import asyncio
import codecs
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import chain
from typing import Literal

from necli.core.models.background import (
    BackgroundJobSnapshot,
    BackgroundJobState,
    BackgroundTaskNotification,
)
from necli.core.models.events import BackgroundJobEvent, BackgroundJobProgress
from necli.core.models.tools import ToolResult
from necli.core.ports.events import EventSink
from necli.infrastructure.tools.shell_process import (
    attach_windows_job,
    close_windows_job,
    resume_windows_process,
    shell_process_args,
    terminate_process_tree,
)


class _OutputBuffer:
    """Retain complete output or bounded head and tail portions"""

    def __init__(self, *, limit: int | None = 1_000_000) -> None:
        """Initialize the output buffer"""
        self._head_limit: int | None = None
        self._tail_limit = 0

        if limit is not None:
            self._head_limit = limit // 2
            self._tail_limit = limit - self._head_limit

        self._head: list[str] = []
        self._tail: deque[str] = deque()
        self._tail_chars = 0
        self.total_chars = 0

    def write(self, *, text: str) -> None:
        """Append command output"""
        previous_total = self.total_chars
        self.total_chars += len(text)

        if self._head_limit is None:
            self._head.append(text)
            return

        remaining = self._head_limit - previous_total

        if remaining > 0:
            self._head.append(text[:remaining])
            text = text[remaining:]

        if text:
            self._tail.append(text)
            self._tail_chars += len(text)

        while self._tail_chars > self._tail_limit:
            excess = self._tail_chars - self._tail_limit
            first = self._tail.popleft()

            if len(first) > excess:
                self._tail.appendleft(first[excess:])
                self._tail_chars -= excess
            else:
                self._tail_chars -= len(first)

    def snapshot(self, *, max_chars: int | None = None) -> str:
        """Return retained output with truncation markers"""
        marker = ""
        retained_chars = self.total_chars

        if self._head_limit is not None:
            retained_chars = min(self.total_chars, self._head_limit) + self._tail_chars

        skipped = self.total_chars - retained_chars

        if skipped > 0:
            marker = f"\n... [{skipped} chars skipped] ...\n"
            retained_chars += len(marker)

        if max_chars is None or retained_chars <= max_chars:
            return "".join(chain(self._head, (marker,), self._tail))

        remaining = max_chars

        if max_chars <= 0:
            remaining = max(0, retained_chars + max_chars)

        return self._bounded_snapshot(remaining=remaining, marker=marker, hidden=retained_chars - max_chars)

    def _bounded_snapshot(self, *, remaining: int, marker: str, hidden: int) -> str:
        """Join only chunks intersecting the requested suffix"""
        chunks = []

        for chunk in chain(reversed(self._tail), (marker,), reversed(self._head)):
            if remaining == 0:
                break

            chunks.append(chunk[-remaining:])
            remaining = max(0, remaining - len(chunk))

        chunks.append(f"... [{hidden} earlier chars hidden in live view] ...\n")
        return "".join(reversed(chunks))


@dataclass
class _Job:
    """Store private mutable process state"""

    id: str
    command: str
    cwd: str
    source_tool_call_id: str
    deliver_result: bool
    visible: bool
    timeout: float
    buffer: _OutputBuffer
    status: str = "running"
    output: str = ""
    exit_code: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    delivered: bool = False
    revision: int = 0
    cancel_requested: bool = False
    process_result: int | Exception | None = None
    open_pipes: int = 0
    changed: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    finished: threading.Event = field(default_factory=threading.Event)


def _stop_process(*, process: subprocess.Popen, force: bool = False) -> None:
    """Signal an owned process group"""
    try:
        terminate_process_tree(process=process, force=force)
    except ProcessLookupError:
        return


class BackgroundSupervisor:
    """Implement completion delivery and process control for one owner"""

    def __init__(self, *, event_sink: EventSink) -> None:
        """Initialize inert owner state"""
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._external_results: list[ToolResult] = []
        self._interruptions: list[str] = []
        self._external_running = 0
        self._counter = 0
        self._event_sink = event_sink
        self._observers: list[Callable[[BackgroundJobSnapshot, Literal["started", "finished"]], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._finish_event: asyncio.Event | None = None
        self._closed = False

    def bind_event_sink(self, *, event_sink: EventSink) -> None:
        """Replace the lifecycle recipient under the owner lock"""
        with self._lock:
            self._event_sink = event_sink

    def register_event_loop(self, *, loop: asyncio.AbstractEventLoop) -> None:
        """Bind a completion event and preserve pending notifications"""
        with self._lock:
            self._loop = loop
            self._finish_event = asyncio.Event()

            if self._pending_locked():
                self._finish_event.set()

    def get_finish_event(self) -> asyncio.Event | None:
        """Return the owner completion event"""
        with self._lock:
            return self._finish_event

    def _pending_locked(self) -> bool:
        """Report protected undelivered completions"""
        return bool(self._external_results) or any(job.deliver_result and job.finished.is_set() and not job.delivered for job in self._jobs.values())

    def signal_finish(self) -> None:
        """Wake the frontend after work ends, even when there is no result to deliver"""
        with self._lock:
            loop = self._loop
            event = self._finish_event

        if loop is not None and event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                if not loop.is_closed():
                    raise

    def clear_finish_event(self, *, force: bool = False) -> None:
        """Clear the event only when completion delivery is safe"""
        with self._lock:
            if self._finish_event is not None and (force or not self._pending_locked()):
                self._finish_event.clear()

    def has_pending_finished(self) -> bool:
        """Report undelivered completions"""
        with self._lock:
            return self._pending_locked()

    def running(self) -> bool:
        """Report running or undelivered work"""
        with self._lock:
            return self._external_running > 0 or bool(self._external_results) or any(
                not job.delivered for job in self._jobs.values()
            )

    def register_external_work(self) -> None:
        """Record external work starting"""
        with self._lock:
            if self._closed:
                raise RuntimeError("Background supervisor is closed")

            self._external_running += 1

    def finish_external_work(self) -> None:
        """Record external work finishing"""
        with self._lock:
            self._external_running = max(0, self._external_running - 1)

        self.signal_finish()

    def publish_external_result(self, *, result: ToolResult) -> None:
        """Queue an external result without changing identity"""
        with self._lock:
            self._external_results.append(result)
            self._external_running = max(0, self._external_running - 1)

        self.signal_finish()

    def record_interruption(self, *, message: str) -> None:
        """Queue an interruption without signalling background completion"""
        with self._lock:
            self._interruptions.append(message)

    def consume_interruptions(self) -> tuple[str, ...]:
        """Consume current-conversation interruption markers once"""
        with self._lock:
            messages = tuple(self._interruptions)
            self._interruptions.clear()
            return messages

    def discard_delivery(self) -> None:
        """Detach pending work when switching to a different conversation.

        A running shell process keeps its snapshot and remains waitable, but its
        eventual completion must not inject an old tool result into a new chat.
        External subagent tasks are cancelled and joined by the caller first.
        """
        with self._lock:
            self._external_results.clear()
            self._interruptions.clear()

            for job in self._jobs.values():
                job.deliver_result = False
                job.delivered = True

    def _job_metadata_locked(self, *, job: _Job) -> dict:
        """Read job metadata shared by progress and full snapshots"""
        return dict(id=job.id, command=job.command, cwd=job.cwd, source_tool_call_id=job.source_tool_call_id, status=job.status, exit_code=job.exit_code, started_at=job.started_at, finished_at=job.finished_at, delivered=job.delivered, revision=job.revision, cancel_requested=job.cancel_requested, deliver_result=job.deliver_result, visible=job.visible, timeout=job.timeout)

    def _snapshot_locked(self, *, job: _Job) -> BackgroundJobSnapshot:
        """Copy private job state into immutable facts"""
        output = job.output

        if job.status == "running":
            output = job.buffer.snapshot()

        return BackgroundJobSnapshot(output=output, **self._job_metadata_locked(job=job))

    def snapshot(self, *, job_id: str) -> BackgroundJobSnapshot | None:
        """Read immutable job facts under lock"""
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None:
                return None

            return self._snapshot_locked(job=job)

    def snapshot_job_state(self, *, job_id: str) -> BackgroundJobState | None:
        """Read immutable job metadata without assembling retained output"""
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None:
                return None

            return BackgroundJobState(**self._job_metadata_locked(job=job))

    def snapshots(self, *, job_id: str | None = None, visible_only: bool = False, include_finished: bool = True) -> tuple[BackgroundJobSnapshot, ...]:
        """Copy retained output only for jobs matching the requested filters"""
        with self._lock:
            if job_id is None:
                jobs = self._jobs.values()
            else:
                job = self._jobs.get(job_id)

                if job is None:
                    return ()

                jobs = (job,)

            return tuple(
                self._snapshot_locked(job=job)
                for job in jobs
                if (not visible_only or job.visible) and (include_finished or job.status == "running")
            )

    def snapshot_job_output(self, *, job_id: str, max_chars: int | None = None) -> str:
        """Read bounded output under lock"""
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None:
                return ""

            return job.buffer.snapshot(max_chars=max_chars)

    def add_job_observer(self, *, callback: Callable[[BackgroundJobSnapshot, Literal["started", "finished"]], None]) -> None:
        """Register an owner-local lifecycle observer"""
        with self._lock:
            if callback not in self._observers:
                self._observers.append(callback)

    def _emit(self, *, snapshot: BackgroundJobSnapshot, kind: Literal["started", "updated", "detached"], lifecycle: Literal["started", "finished"] | None = None) -> None:
        """Publish immutable snapshots outside the state lock"""
        if not snapshot.visible:
            return

        with self._lock:
            sink = self._event_sink
            observers = tuple(self._observers)

        sink.emit(event=BackgroundJobEvent(kind=kind, job=snapshot))

        if lifecycle is not None:
            for callback in observers:
                callback(snapshot, lifecycle)

    def _append_output(self, *, job: _Job, text: str, stderr: bool) -> None:
        """Retain output and advance the revision"""
        if not text:
            return

        if stderr:
            text = f"[stderr] {text}"

        with self._lock:
            if job.status != "running":
                return

            job.buffer.write(text=text)
            job.revision += 1

            if not job.visible:
                return

            state = BackgroundJobState(**self._job_metadata_locked(job=job))
            sink = self._event_sink

        sink.emit(event=BackgroundJobProgress(job=state))

    def _read_pipe(self, *, job: _Job, stream, stderr: bool) -> None:
        """Decode one process output pipe"""
        decoder = codecs.getincrementaldecoder(encoding="utf-8")(errors="replace")

        try:
            while True:
                chunk = os.read(stream.fileno(), 65536)

                if not chunk:
                    break

                self._append_output(job=job, text=decoder.decode(chunk), stderr=stderr)

            self._append_output(job=job, text=decoder.decode(b"", final=True), stderr=stderr)
        finally:
            try:
                stream.close()
            finally:
                with self._lock:
                    job.open_pipes -= 1
                    job.changed.set()

    def _wait_for_exit(self, *, job: _Job, process: subprocess.Popen) -> None:
        """Reap the shell and signal its controller without a polling timeout"""
        try:
            result = process.wait()
        except Exception as error:
            result = error

        with self._lock:
            job.process_result = result
            job.changed.set()

    def _wait_for_process_group(self, *, job: _Job, process: subprocess.Popen) -> tuple[int, bool]:
        """Wait for shell exit and pipe closure, escalating at the active deadlines"""
        deadline = job.started_at + job.timeout
        timed_out = False
        draining_pipes = False
        stop_started_at = None
        killed = False

        while True:
            with self._lock:
                result = job.process_result
                cancelled = job.cancel_requested
                job.changed.clear()

                if isinstance(result, Exception):
                    raise result

                if result is not None and job.open_pipes == 0:
                    return result, timed_out

            if result is not None and not draining_pipes:
                draining_pipes = True
                stop_started_at = None
                killed = False

            now = time.monotonic()
            wake_at = None
            signal_force = None

            if cancelled or now >= deadline:
                if not cancelled:
                    timed_out = True

                if stop_started_at is None:
                    stop_started_at = now
                    signal_force = cancelled
                elif not killed and (cancelled or now >= stop_started_at + 2):
                    signal_force = True

                if not killed and signal_force is not True:
                    wake_at = stop_started_at + 2
                elif result is not None:
                    wake_at = stop_started_at + 4

                    if now >= wake_at:
                        return result, timed_out
            else:
                wake_at = deadline

            if signal_force is not None:
                _stop_process(process=process, force=signal_force)
                killed = signal_force

            wait_timeout = None

            if wake_at is not None:
                wait_timeout = max(0.0, wake_at - time.monotonic())

            job.changed.wait(timeout=wait_timeout)

    def _run_job(self, *, job: _Job, env: dict[str, str], argv: tuple[str, ...] | None) -> None:
        """Execute and finalize one owned shell job"""
        readers: list[threading.Thread] = []
        process = None
        timed_out = False

        try:
            kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False, bufsize=0, cwd=job.cwd, env=env | {"PYTHONUNBUFFERED": "1"})

            if argv is None:
                shell_command, use_shell = shell_process_args(command=job.command)
            else:
                shell_command, use_shell = argv, False

            if sys.platform != "win32":
                kwargs["start_new_session"] = True

                if use_shell:
                    kwargs["executable"] = "/bin/bash"
            else:
                kwargs["creationflags"] = 0x00000004  # CREATE_SUSPENDED

            with self._lock:
                if self._closed:
                    job.cancel_requested = True
                    raise RuntimeError("Background supervisor is closed")

                process = subprocess.Popen(args=shell_command, shell=use_shell, **kwargs)
                if sys.platform == "win32":
                    attach_windows_job(process=process)
                    process._necli_suspended = True
                    resume_windows_process(process=process)

                for stream, stderr in ((process.stdout, False), (process.stderr, True)):
                    reader = threading.Thread(target=self._read_pipe, kwargs=dict(job=job, stream=stream, stderr=stderr), daemon=True)
                    reader.start()
                    readers.append(reader)
                    job.open_pipes += 1

                threading.Thread(target=self._wait_for_exit, kwargs=dict(job=job, process=process), daemon=True).start()

            exit_code, timed_out = self._wait_for_process_group(job=job, process=process)

            with self._lock:
                job.output = job.buffer.snapshot() or "(no output)"
                if timed_out and not job.cancel_requested:
                    job.output = f"Command timed out after {job.timeout:g}s\n{job.output}"

                if job.cancel_requested:
                    job.status = "cancelled"
                    job.exit_code = 130
                elif timed_out:
                    job.status = "timeout"
                    job.exit_code = -1
                elif exit_code == 0:
                    job.status = "done"
                    job.exit_code = exit_code
                else:
                    job.status = "error"
                    job.exit_code = exit_code

                job.finished_at = time.monotonic()
                job.revision += 1
        except Exception as error:
            if process is not None:
                try:
                    _stop_process(process=process, force=True)
                except (OSError, subprocess.SubprocessError) as stop_error:
                    error = RuntimeError(f"{error}; process tree termination failed: {stop_error}")
                else:
                    process.wait()

            for reader in readers:
                reader.join(timeout=0.1)

            with self._lock:
                job.output = f"{job.buffer.snapshot()}\nError: {error}"
                job.exit_code = -1
                job.status = "error"

                if job.cancel_requested:
                    job.exit_code = 130
                    job.status = "cancelled"

                job.finished_at = time.monotonic()
                job.revision += 1
        finally:
            if process is not None:
                close_windows_job(process=process)
            with self._lock:
                snapshot = self._snapshot_locked(job=job)

            try:
                self._emit(snapshot=snapshot, kind="updated", lifecycle="finished")
            finally:
                with self._lock:
                    notify = not job.delivered

                    if not job.deliver_result:
                        job.delivered = True

                    job.finished.set()

                if notify:
                    self.signal_finish()

    def start_background(self, *, command: str, cwd: str, env: dict[str, str], source_tool_call_id: str = "", visible: bool = True, deliver_result: bool = True, timeout: float = 3600, argv: tuple[str, ...] | None = None, retain_full_output: bool = False) -> str:
        """Start an owned job and return its identifier"""
        with self._lock:
            if self._closed:
                raise RuntimeError("Background supervisor is closed")

            self._counter += 1
            if retain_full_output:
                buffer = _OutputBuffer(limit=None)
            else:
                buffer = _OutputBuffer()

            job = _Job(id=f"bg-{self._counter}", command=command, cwd=cwd, source_tool_call_id=source_tool_call_id, visible=visible, deliver_result=deliver_result, delivered=not deliver_result, timeout=timeout, buffer=buffer)
            self._jobs[job.id] = job
            snapshot = self._snapshot_locked(job=job)

        try:
            self._emit(snapshot=snapshot, kind="started", lifecycle="started")
        except Exception:
            with self._lock:
                del self._jobs[job.id]

            raise

        with self._lock:
            if not self._closed:
                job.thread = threading.Thread(target=self._run_job, kwargs=dict(job=job, env=dict(env), argv=argv), daemon=True)
                job.thread.start()
                return job.id

            job.cancel_requested = True
            job.status = "cancelled"
            job.exit_code = 130
            job.output = job.buffer.snapshot() or "(no output)"
            job.finished_at = time.monotonic()
            job.revision += 1
            snapshot = self._snapshot_locked(job=job)

        try:
            self._emit(snapshot=snapshot, kind="updated", lifecycle="finished")
        finally:
            with self._lock:
                job.finished.set()

            self.signal_finish()

        return job.id

    def cancel_background(self, *, job_id: str) -> bool:
        """Cancel one owned process"""
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None or job.status != "running":
                return False

            if job.cancel_requested:
                return False

            if job.visible and job.deliver_result:
                self._interruptions.append(f"[Background task interrupted by user: {job.id}]\nCommand: {job.command}")

            job.cancel_requested = True
            job.deliver_result = False
            job.revision += 1
            job.changed.set()
            event = None
            sink = self._event_sink

            if job.visible:
                event = BackgroundJobProgress(job=BackgroundJobState(**self._job_metadata_locked(job=job)))

        if event is not None:
            sink.emit(event=event)

        return True

    def wait_background_result(self, *, job_id: str) -> ToolResult:
        """Join and return one hidden result"""
        with self._lock:
            job = self._jobs.get(job_id)

        if job is None:
            return ToolResult(name="shell", status="error", output=f"Background job {job_id} disappeared", exit_code=-1)

        job.finished.wait()

        if job.thread is not None:
            job.thread.join()

        with self._lock:
            self._jobs.pop(job_id, None)
            job.delivered = True
            snapshot = self._snapshot_locked(job=job)

        self._emit(snapshot=snapshot, kind="detached")
        status = "error"
        output = job.output

        if job.status == "done":
            status = "ok"
        elif job.status == "cancelled":
            output = f"[cancelled by user]\n{output}"

        return ToolResult(name="shell", status=status, output=output, exit_code=job.exit_code, command=job.command, source_call_id=job.source_tool_call_id)

    def drain(self) -> list[ToolResult | BackgroundTaskNotification]:
        """Deliver pending results once and emit detachment snapshots"""
        detached = []

        with self._lock:
            results: list[ToolResult | BackgroundTaskNotification] = list(self._external_results)
            self._external_results.clear()

            for job in tuple(self._jobs.values()):
                if not job.deliver_result or not job.finished.is_set() or job.delivered:
                    continue

                job.delivered = True
                state_word = {"done": "completed", "cancelled": "cancelled", "timeout": "timed_out", "error": "failed"}[job.status]
                results.append(BackgroundTaskNotification(task_id=job.id, source_tool_call_id=job.source_tool_call_id, status=state_word, exit_code=job.exit_code, elapsed_seconds=max(0.0, job.finished_at - job.started_at), command=job.command, cwd=job.cwd, output=job.output))
                detached.append(self._snapshot_locked(job=job))
                del self._jobs[job.id]

        for snapshot in detached:
            self._emit(snapshot=snapshot, kind="detached")

        return results

    def close(self) -> None:
        """Cancel and join owned workers idempotently"""
        with self._lock:
            self._closed = True
            jobs = tuple(job for job in self._jobs.values() if job.thread is not None)

            for job in self._jobs.values():
                if job.thread is None:
                    job.cancel_requested = True

        for job in jobs:
            self.cancel_background(job_id=job.id)

        for job in jobs:
            if job.thread is not threading.current_thread():
                job.thread.join()
