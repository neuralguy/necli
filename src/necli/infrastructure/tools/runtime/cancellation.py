import threading

from necli.core.ports.background import BackgroundProcessControl


class CancellationScope:
    """Cancel the managed job bound to one execution"""

    def __init__(self, *, processes: BackgroundProcessControl) -> None:
        """Initialize cancellation state with explicit process ownership"""
        self._processes = processes
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._job_id: str | None = None

    def bind_job(self, *, job_id: str) -> None:
        """Bind a job and apply previously requested cancellation"""
        with self._lock:
            self._job_id = job_id
            cancelled = self._cancelled.is_set()

        if cancelled:
            self._processes.cancel_background(job_id=job_id)

    def clear_job(self, *, job_id: str) -> None:
        """Clear only the matching bound job"""
        with self._lock:
            if self._job_id == job_id:
                self._job_id = None

    def cancel(self) -> None:
        """Request cancellation of the current bound job"""
        with self._lock:
            self._cancelled.set()
            job_id = self._job_id

        if job_id is not None:
            self._processes.cancel_background(job_id=job_id)
