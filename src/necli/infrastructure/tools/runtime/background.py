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
from io import StringIO
from typing import Literal

from necli.core.models.background import BackgroundJobSnapshot, BackgroundTaskNotification
from necli.core.models.events import BackgroundJobEvent
from necli.core.models.tools import ToolResult
from necli.core.ports.events import EventSink
from necli.infrastructure.tools.shell_process import shell_process_args, terminate_process_tree


class _OutputBuffer:
    """Retain bounded head and tail portions of command output"""

    def __init__(self, *, limit: int = 1_000_000) -> None:
        """Initialize retained output limits"""
        self._limit = limit
        self._head_limit = limit // 2
        self._tail_limit = limit - self._head_limit
        self._head = StringIO()
        self._tail: deque[str] = deque()
        self._tail_chars = 0
        self.total_chars = 0

    def write(self, *, text: str) -> None:
        """Append bounded output"""
        self.total_chars += len(text)
        remaining = self._head_limit - self._head.tell()

        if remaining > 0:
            self._head.write(text[:remaining])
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
        head = self._head.getvalue()
        tail = "".join(self._tail)
        text = head + tail

        if self.total_chars > self._limit:
            skipped = self.total_chars - len(head) - len(tail)
            text = f"{head}\n... [{skipped} chars skipped] ...\n{tail}"

        if max_chars is not None and len(text) > max_chars:
            skipped = len(text) - max_chars
            text = f"... [{skipped} earlier chars hidden in live view] ...\n{text[-max_chars:]}"

        return text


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
    status: str = "running"
    output: str = ""
    exit_code: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    delivered: bool = False
    revision: int = 0
    cancel_requested: bool = False
    process: subprocess.Popen | None = None
    thread: threading.Thread | None = None
    buffer: _OutputBuffer = field(default_factory=_OutputBuffer)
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

        self.signal_finish()

    def get_finish_event(self) -> asyncio.Event | None:
        """Return the owner completion event"""
        with self._lock:
            return self._finish_event

    def _pending_locked(self) -> bool:
        """Report protected undelivered completions"""
        return bool(self._external_results) or any(job.finished.is_set() and not job.delivered for job in self._jobs.values())

    def _refresh_event(self) -> None:
        """Set or clear the event from current protected state"""
        with self._lock:
            if self._finish_event is not None:
                if self._pending_locked():
                    self._finish_event.set()
                else:
                    self._finish_event.clear()

    def signal_finish(self) -> None:
        """Schedule a pending-state refresh on the bound loop"""
        with self._lock:
            loop = self._loop

        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._refresh_event)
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
            return self._external_running > 0 or self._pending_locked() or any(job.status == "running" and job.deliver_result for job in self._jobs.values())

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

        self.signal_finish()

    def _snapshot_locked(self, *, job: _Job) -> BackgroundJobSnapshot:
        """Copy private job state into immutable facts"""
        output = job.output

        if job.status == "running":
            output = job.buffer.snapshot()

        return BackgroundJobSnapshot(id=job.id, command=job.command, cwd=job.cwd, source_tool_call_id=job.source_tool_call_id, status=job.status, output=output, exit_code=job.exit_code, started_at=job.started_at, finished_at=job.finished_at, delivered=job.delivered, revision=job.revision, cancel_requested=job.cancel_requested, deliver_result=job.deliver_result, visible=job.visible, timeout=job.timeout)

    def snapshot(self, *, job_id: str) -> BackgroundJobSnapshot | None:
        """Read immutable job facts under lock"""
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None:
                return None

            return self._snapshot_locked(job=job)

    def snapshots(self) -> tuple[BackgroundJobSnapshot, ...]:
        """Read all retained job facts under the state lock"""
        with self._lock:
            return tuple(self._snapshot_locked(job=job) for job in self._jobs.values())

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
            if job.finished.is_set():
                # An escaped descendant can outlive the finalized job and
                # emit output later. Never resurrect its detached UI row.
                return
            job.buffer.write(text=text)
            job.revision += 1
            snapshot = self._snapshot_locked(job=job)

        self._emit(snapshot=snapshot, kind="updated")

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
            stream.close()

    def _run_job(self, *, job: _Job, env: dict[str, str]) -> None:
        """Execute and finalize one owned shell job"""
        readers: list[threading.Thread] = []
        process = None
        timed_out = False

        try:
            kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False, bufsize=0, cwd=job.cwd, env=env | {"PYTHONUNBUFFERED": "1"})

            shell_command, use_shell = shell_process_args(command=job.command)
            if sys.platform != "win32":
                kwargs.update(executable="/bin/bash", start_new_session=True)

            with self._lock:
                if self._closed:
                    job.cancel_requested = True
                    raise RuntimeError("Background supervisor is closed")

                process = subprocess.Popen(args=shell_command, shell=use_shell, **kwargs)
                job.process = process

                for stream, stderr in ((process.stdout, False), (process.stderr, True)):
                    reader = threading.Thread(target=self._read_pipe, kwargs=dict(job=job, stream=stream, stderr=stderr), daemon=True)
                    reader.start()
                    readers.append(reader)

            deadline = job.started_at + job.timeout
            cancel_sent_at = None

            while process.poll() is None:
                with self._lock:
                    cancelled = job.cancel_requested

                if cancelled or time.monotonic() >= deadline:
                    if not cancelled:
                        timed_out = True

                    if cancel_sent_at is None:
                        cancel_sent_at = time.monotonic()
                        _stop_process(process=process, force=cancelled)
                    elif time.monotonic() - cancel_sent_at >= 2:
                        _stop_process(process=process, force=True)

                time.sleep(0.02)

            exit_code = process.wait()

            # The shell may exit while descendants still hold stdout/stderr
            # open (for example ``sleep 60 &``). A plain reader.join() then
            # blocks past cancellation and even past the job's timeout.
            # Keep supervising the process group until all pipes are closed.
            pipe_cancel_sent_at = None
            while any(reader.is_alive() for reader in readers):
                now = time.monotonic()
                with self._lock:
                    cancelled = job.cancel_requested

                if cancelled or now >= deadline:
                    if not cancelled:
                        timed_out = True
                    if pipe_cancel_sent_at is None:
                        pipe_cancel_sent_at = now
                        _stop_process(process=process, force=cancelled)
                    elif now - pipe_cancel_sent_at >= 2:
                        _stop_process(process=process, force=True)

                # Bounded joins keep cancellation observable even if a pipe
                # owner remains alive after its parent exited.
                for reader in readers:
                    if reader.is_alive():
                        reader.join(timeout=0.05)

                if pipe_cancel_sent_at is not None and time.monotonic() - pipe_cancel_sent_at >= 4:
                    # A descendant may have escaped the shell's process group.
                    # Reader threads are daemons; never wait indefinitely for
                    # an inherited descriptor we no longer control.
                    break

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
            with self._lock:
                job.process = None
                snapshot = self._snapshot_locked(job=job)

            try:
                self._emit(snapshot=snapshot, kind="updated", lifecycle="finished")
            finally:
                with self._lock:
                    job.finished.set()

                self.signal_finish()

    def start_background(self, *, command: str, cwd: str, env: dict[str, str], source_tool_call_id: str = "", visible: bool = True, deliver_result: bool = True, timeout: float = 3600) -> str:
        """Start an owned job and return its identifier"""
        with self._lock:
            if self._closed:
                raise RuntimeError("Background supervisor is closed")

            self._counter += 1
            job = _Job(id=f"bg-{self._counter}", command=command, cwd=cwd, source_tool_call_id=source_tool_call_id, visible=visible, deliver_result=deliver_result, delivered=not deliver_result, timeout=timeout)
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
                job.thread = threading.Thread(target=self._run_job, kwargs=dict(job=job, env=dict(env)), daemon=True)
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
            job.delivered = True
            job.revision += 1
            process = job.process
            snapshot = self._snapshot_locked(job=job)

        if process is not None:
            _stop_process(process=process, force=True)

        self._emit(snapshot=snapshot, kind="updated")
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
        self.signal_finish()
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
                if not job.finished.is_set() or job.delivered:
                    continue

                job.delivered = True
                state_word = {"done": "completed", "cancelled": "cancelled", "timeout": "timed_out", "error": "failed"}[job.status]
                results.append(BackgroundTaskNotification(task_id=job.id, source_tool_call_id=job.source_tool_call_id, status=state_word, exit_code=job.exit_code, elapsed_seconds=max(0.0, job.finished_at - job.started_at), command=job.command, cwd=job.cwd, output=job.output))
                detached.append(self._snapshot_locked(job=job))
                del self._jobs[job.id]

        for snapshot in detached:
            self._emit(snapshot=snapshot, kind="detached")

        self.signal_finish()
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
