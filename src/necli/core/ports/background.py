import asyncio
from collections.abc import Callable, Sequence
from typing import Literal, Protocol

from necli.core.models.background import (
    BackgroundJobSnapshot,
    BackgroundJobState,
    BackgroundTaskNotification,
)
from necli.core.models.tools import ToolResult
from necli.core.ports.events import EventSink


class BackgroundManager(Protocol):
    """Own completion delivery and external asynchronous work"""

    def running(self) -> bool:
        """Report whether running or undelivered background work remains"""

    def drain(self) -> Sequence[ToolResult | BackgroundTaskNotification]:
        """Return completed notifications and external results without changing identity"""

    def record_interruption(self, *, message: str) -> None:
        """Retain an interruption marker until the next user turn without waking the agent"""

    def consume_interruptions(self) -> tuple[str, ...]:
        """Return and clear interruption markers for the current conversation"""

    def discard_delivery(self) -> None:
        """Drop old-session notifications without killing observable shell processes"""

    def register_event_loop(self, *, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the asynchronous completion loop"""

    def get_finish_event(self) -> asyncio.Event | None:
        """Return the event for finished work, including cancellation without a result"""

    def clear_finish_event(self, *, force: bool = False) -> None:
        """Clear completion notification when safe or forced"""

    def has_pending_finished(self) -> bool:
        """Report undelivered completed work"""

    def register_external_work(self) -> None:
        """Record external work starting"""

    def finish_external_work(self) -> None:
        """Record external work finishing"""

    def publish_external_result(self, *, result: ToolResult) -> None:
        """Queue a completed external tool result"""

    def bind_event_sink(self, *, event_sink: EventSink) -> None:
        """Replace the lifecycle event recipient"""

    def close(self) -> None:
        """Close owned background work"""


class BackgroundProcessControl(Protocol):
    """Control managed shell processes without exposing process objects"""

    def start_background(self, *, command: str, cwd: str, env: dict[str, str], source_tool_call_id: str = "", visible: bool = True, deliver_result: bool = True, timeout: float = 3600, argv: tuple[str, ...] | None = None, retain_full_output: bool = False) -> str:
        """Start a managed shell command and return its job identifier"""

    def wait_background_result(self, *, job_id: str) -> ToolResult:
        """Wait synchronously for one managed result"""

    def cancel_background(self, *, job_id: str) -> bool:
        """Request cancellation of one managed job"""

    def snapshot(self, *, job_id: str) -> BackgroundJobSnapshot | None:
        """Read the current immutable job state or report absence"""

    def snapshot_job_state(self, *, job_id: str) -> BackgroundJobState | None:
        """Read immutable job metadata without assembling retained output"""

    def snapshots(self, *, job_id: str | None = None, visible_only: bool = False, include_finished: bool = True) -> tuple[BackgroundJobSnapshot, ...]:
        """Read complete retained snapshots matching the requested job filters"""

    def snapshot_job_output(self, *, job_id: str, max_chars: int | None = None) -> str:
        """Read retained output for one managed job"""

    def add_job_observer(self, *, callback: Callable[[BackgroundJobSnapshot, Literal["started", "finished"]], None]) -> None:
        """Register a callback receiving immutable lifecycle snapshots"""
