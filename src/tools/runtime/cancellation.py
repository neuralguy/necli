"""Coordinate cancellation between asynchronous agent tasks and synchronous tools

Objects:
    _current_scope - Stores the cancellation scope active in the current execution context

Classes:
    CancellationScope - Tracks cancellation state and the managed background job of a synchronous tool
        __init__ - Initializes an active scope without a bound job
        bind_job - Binds a managed background job and immediately cancels it when cancellation was already requested
        clear_job - Removes a completed job when it is still bound to this scope
        cancel - Records cancellation and stops the currently bound managed background job

Functions:
    use_cancellation_scope - Activates a cancellation scope for synchronous tool execution
    current_cancellation_scope - Returns the cancellation scope active in the current execution context
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from tools.runtime.background import cancel_background


class CancellationScope:
    """Track cancellation state and the managed background job of a synchronous tool"""

    def __init__(self) -> None:
        """Initialize an active scope without a bound job"""
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._job_id: str | None = None

    def bind_job(self, job_id: str) -> None:
        """Bind a managed background job and cancel it if cancellation was already requested"""
        with self._lock:
            self._job_id = job_id
            cancelled = self._cancelled.is_set()

        if cancelled:
            cancel_background(job_id=job_id)

    def clear_job(self, job_id: str) -> None:
        """Remove a completed job when it is still bound to this scope"""
        with self._lock:
            if self._job_id == job_id:
                self._job_id = None

    def cancel(self) -> None:
        """Record cancellation and stop the currently bound managed background job"""
        self._cancelled.set()
        with self._lock:
            job_id = self._job_id

        if job_id is not None:
            cancel_background(job_id=job_id)


_current_scope: ContextVar[CancellationScope | None] = ContextVar(
    "tool_cancellation_scope",
    default=None,
)


@contextmanager
def use_cancellation_scope(
    scope: CancellationScope | None,
) -> Generator[None, None, None]:
    """Activate a cancellation scope for synchronous tool execution"""
    token = _current_scope.set(scope)
    try:
        yield
    finally:
        _current_scope.reset(token)


def current_cancellation_scope() -> CancellationScope | None:
    """Return the cancellation scope active in the current execution context"""
    return _current_scope.get()
