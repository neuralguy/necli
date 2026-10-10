import asyncio
from collections.abc import Callable
from typing import Protocol


class CancellationSource(Protocol):
    """Connect cancellation to a managed shell job"""

    def bind_job(self, *, job_id: str) -> None:
        """Bind the currently executing managed job"""

    def clear_job(self, *, job_id: str) -> None:
        """Clear a job when it is still bound"""

    def cancel(self) -> None:
        """Request cancellation of current work"""


class CancellationSourceFactory(Protocol):
    """Create an independent cancellation source"""

    def __call__(self) -> CancellationSource:
        """Return a new cancellation source"""


class SubagentControlPort(Protocol):
    """Expose execution state and cancellation for one subagent"""

    cancel_scope: CancellationSource
    cancel_requested: bool
    in_tool_thread: bool

    def bind_task(self, *, task: asyncio.Task | None) -> None:
        """Bind cancellation to an asynchronous task"""

    def bind_cancel(self, *, callback: Callable[[bool], None] | None) -> None:
        """Bind a runtime cancellation callback"""

    def set_in_tool_thread(self, *, in_tool_thread: bool) -> None:
        """Record whether a synchronous tool is active"""

    def request_cancel(self) -> bool:
        """Request cancellation and report whether it was accepted"""
