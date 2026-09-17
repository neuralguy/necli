"""Execute queued interactive turns sequentially while preserving separate user messages

Constants:
    KIND_USER: Identifies queued user-message items and is also consumed by slash-result handling
    KIND_SLASH: Identifies queued internal slash-command items

Classes:
    QueueItem: Stores the kind and text of one queued item
    AgentQueue: Serializes agent turns and internal slash commands while exposing editable pending user messages
        __init__: Initializes callbacks, queue state, and worker synchronization
        submit_user: Enqueues one user message
        submit_slash: Enqueues one internal slash command
        _push: Claims or queues one item and wakes the worker
        _notify: Invokes the optional queue-state callback and logs callback failures
        pending_message_texts: Returns queued user messages and commands that have not entered a running batch
        pop_next_message_for_edit: Removes and returns the next queued user message or command for editing
        status_text: Returns the localized pending user-message count
        _next_batch: Waits for and returns the next runnable queue batch
        worker: Runs queued batches until cancellation or shutdown
        start: Starts the queue worker task
        stop: Cancels and joins the queue worker task
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from config.i18n import t as tr
from config.logger import logger

KIND_USER = "user"
KIND_SLASH = "slash"


@dataclass
class QueueItem:
    """Store the kind and text of one queued item"""

    kind: str
    text: str


class AgentQueue:
    """Serialize agent turns and internal slash commands without merging user messages"""

    def __init__(
        self,
        run_turn: Callable[[list[str]], Awaitable[None]],
        run_slash: Callable[[str], Awaitable[None]],
        on_change: Callable[[], None] | None = None,
    ) -> None:
        """Initialize callbacks, queue state, and worker synchronization"""
        self._run_turn = run_turn
        self._run_slash = run_slash
        self._on_change = on_change
        self.pending: list[QueueItem] = []
        self._claimed: list[QueueItem] = []
        self.busy: bool = False
        self.current_kind: str | None = None
        self._wake = asyncio.Event()
        self._stopped = False
        self._worker_task: asyncio.Task | None = None

    def submit_user(self, text: str) -> None:
        """Enqueue one user message"""
        self._push(item=QueueItem(kind=KIND_USER, text=text))

    def submit_slash(self, text: str) -> None:
        """Enqueue one internal slash command"""
        self._push(item=QueueItem(kind=KIND_SLASH, text=text))

    def _push(self, item: QueueItem) -> None:
        """Claim or queue one item and wake the worker"""

        if not self.busy and self.current_kind is None and not self.pending:
            self._claimed = [item]
            self.current_kind = item.kind
        else:
            self.pending.append(item)

        self.busy = True
        self._wake.set()
        self._notify()

    def _notify(self) -> None:
        """Invoke the optional queue-state callback and log callback failures"""

        if self._on_change is not None:
            try:
                self._on_change()
            except Exception:
                logger.debug("queue on_change failed", exc_info=True)

    def pending_message_texts(self) -> list[str]:
        """Return queued user messages and commands that have not entered a running batch"""
        return [item.text for item in self.pending if not item.text.startswith("\x00")]

    def pop_next_message_for_edit(self) -> str | None:
        """Remove and return the next queued user message or command for editing"""

        for index in range(len(self.pending) - 1, -1, -1):
            if self.pending[index].text.startswith("\x00"):
                continue

            text = self.pending.pop(index).text

            if not self.pending and self.current_kind is None:
                self.busy = False
                self._wake.clear()

            self._notify()
            return text

        return None

    def status_text(self) -> str:
        """Return the localized pending user-message count"""
        n = sum(item.kind == KIND_USER for item in self.pending)

        if not n:
            return ""

        return tr(key="queue.waiting", n=n)

    async def _next_batch(self) -> list[QueueItem] | None:
        """Wait for and return the next runnable queue batch"""

        while True:
            if self._stopped:
                return None

            if self._claimed:
                batch = self._claimed
                self._claimed = []
                return batch

            if self.pending:
                first = self.pending[0]

                if first.kind == KIND_SLASH:
                    return [self.pending.pop(0)]

                return [self.pending.pop(0)]

            self.busy = False
            self.current_kind = None
            self._notify()
            self._wake.clear()
            await self._wake.wait()

    async def worker(self) -> None:
        """Run queued batches until cancellation or shutdown"""

        while not self._stopped:
            batch = await self._next_batch()

            if batch is None:
                return

            self.busy = True
            self.current_kind = batch[0].kind
            self._notify()

            try:
                if batch[0].kind == KIND_SLASH:
                    await self._run_slash(batch[0].text)
                else:
                    await self._run_turn([item.text for item in batch])
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("agent turn failed")
            finally:
                if not self.pending:
                    self.busy = False
                    self.current_kind = None

                self._notify()

    def start(self) -> asyncio.Task:
        """Start the queue worker task"""
        self._worker_task = asyncio.create_task(self.worker(), name="agent-queue")
        return self._worker_task

    async def stop(self) -> None:
        """Cancel and join the queue worker task"""
        self._stopped = True
        self._wake.set()

        if self._worker_task is not None:
            self._worker_task.cancel()

            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task


