import asyncio
from collections.abc import Callable

from necli.core.ports.cancellation import CancellationSourceFactory


class SubagentControl:
    """Own runtime cancellation state and task binding for a subagent"""

    def __init__(self, *, cancellation_factory: CancellationSourceFactory, on_cancel: Callable[[], None] | None = None) -> None:
        """Initialize the runtime control state"""
        self.cancel_scope = cancellation_factory()
        self.cancel_requested = False
        self._on_cancel = on_cancel
        self.in_tool_thread = False
        self._cancel_callback: Callable[[bool], None] | None = None

    def bind_task(self, *, task: asyncio.Task | None) -> None:
        """Bind cancellation to the executing task"""
        if task is None:
            self._cancel_callback = None
            return

        loop = task.get_loop()

        def cancel_task(in_tool_thread: bool) -> None:
            """Cancel the bound task from any thread and wake its loop immediately"""
            if loop.is_closed():
                task.cancel()
                return

            loop.call_soon_threadsafe(task.cancel)

        self._cancel_callback = cancel_task

    def bind_cancel(self, *, callback: Callable[[bool], None] | None) -> None:
        """Bind the runtime-specific cancellation operation"""
        self._cancel_callback = callback

    def set_in_tool_thread(self, *, in_tool_thread: bool) -> None:
        """Record whether execution is currently inside a tool thread"""
        self.in_tool_thread = in_tool_thread

    def request_cancel(self) -> bool:
        """Request cancellation and report whether a request was accepted"""
        if self.cancel_requested:
            return False

        self.cancel_requested = True

        if self._on_cancel is not None:
            self._on_cancel()

        self.cancel_scope.cancel()

        if self._cancel_callback is not None:
            self._cancel_callback(self.in_tool_thread)

        return True
