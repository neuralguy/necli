from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from necli.core.models.telegram import IncomingDocument
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.shared.localization import Localization

KIND_USER = "user"
KIND_SLASH = "slash"
KIND_TELEGRAM = "telegram"


@dataclass
class QueueItem:
    """Store the kind and text of one queued item"""

    kind: str
    text: str
    images: list[bytes] = field(default_factory=list)
    telegram_message_id: int | None = None
    documents: tuple[IncomingDocument, ...] = ()
    submitted_while_waiting: bool = False
    urgent: bool = False


class AgentQueue:
    """Serialize agent turns and internal slash commands without merging user messages"""

    def __init__(
        self,
        run_turn: Callable[[list[str]], Awaitable[None]],
        run_slash: Callable[[str], Awaitable[None]],
        on_change: Callable[[], None] | None = None,
        run_telegram_turn: Callable[..., Awaitable[None]] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        *,
        localization: Localization,
        diagnostics: DiagnosticSink,
        is_waiting: Callable[[], bool],
        on_telegram_start: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        """Initialize callbacks, queue state, and worker synchronization"""
        self._localization = localization
        self._diagnostics = diagnostics
        self._is_waiting = is_waiting
        self._run_turn = run_turn
        self._run_telegram_turn = run_telegram_turn or run_turn
        self._run_slash = run_slash
        self._on_change = on_change
        self._on_error = on_error
        self._on_telegram_start = on_telegram_start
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

    def submit_slash(self, text: str, *, urgent: bool = False) -> None:
        """Enqueue an internal command, placing urgent controls before waiting submissions"""
        self._push(item=QueueItem(kind=KIND_SLASH, text=text, urgent=urgent))

    def submit_telegram(
        self, text: str, images: list[bytes] | None = None, message_id: int | None = None,
        documents: tuple[IncomingDocument, ...] = (),
    ) -> None:
        """Enqueue one Telegram user message with its attachments and source identity"""
        self._push(item=QueueItem(
            kind=KIND_TELEGRAM, text=text, images=images or [], telegram_message_id=message_id, documents=documents,
        ))

    def is_telegram_pending(self, *, message_id: int) -> bool:
        """Report whether a Telegram message is still waiting for execution"""
        return any(item.telegram_message_id == message_id for item in self.pending)

    def cancel_telegram(self, *, message_id: int) -> bool:
        """Remove one waiting Telegram message without changing the order of its neighbors"""

        for index, item in enumerate(self.pending):
            if item.telegram_message_id == message_id:
                self.pending.pop(index)
                self._notify()
                return True

        return False

    def _push(self, item: QueueItem) -> None:
        """Claim or queue one item and wake the worker"""

        waiting = self._is_waiting()
        item.submitted_while_waiting = waiting and item.kind != KIND_SLASH

        if not self.busy and self.current_kind is None and (not self.pending or waiting):
            self._claimed = [item]
            self.current_kind = item.kind
        elif item.urgent:
            self.pending.insert(0, item)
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
            except Exception as exc:
                self._diagnostics.record(level="debug", event_name="queue.on_change_failed", message="Queue change callback failed", values={"error": repr(exc)})

    def pending_message_texts(self) -> list[str]:
        """Return queued user messages and commands that have not entered a running batch"""
        texts = []

        for item in self.pending:
            if item.text.startswith("\x00"):
                continue

            texts.append(item.text or ", ".join(document.name for document in item.documents))

        return texts

    def pop_next_message_for_edit(self) -> str | None:
        """Remove and return the next queued user message or command for editing"""

        for index in range(len(self.pending) - 1, -1, -1):
            if self.pending[index].documents or self.pending[index].text.startswith("\x00"):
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

        return self._localization.t(key="queue.waiting", n=n)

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
                waiting = self._is_waiting()

                for index, item in enumerate(self.pending):
                    if item.urgent or item.submitted_while_waiting or (waiting and item.kind == KIND_SLASH):
                        return [self.pending.pop(index)]

                if not waiting:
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
                    texts = [item.text for item in batch]

                    if batch[0].kind == KIND_TELEGRAM:
                        if self._on_telegram_start is not None and batch[0].telegram_message_id is not None:
                            await self._on_telegram_start(message_id=batch[0].telegram_message_id)

                        images = [image for item in batch for image in item.images]

                        documents = tuple(document for item in batch for document in item.documents)

                        if documents:
                            await self._run_telegram_turn(texts=texts, images=images, documents=documents)
                        elif images:
                            await self._run_telegram_turn(texts=texts, images=images)
                        else:
                            await self._run_telegram_turn(texts)
                    else:
                        await self._run_turn(texts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._diagnostics.record(level="error", event_name="queue.turn_failed", message="Agent queue turn failed", values={"error": repr(exc)})
                # Never hide an unhandled turn error in a diagnostics file while
                # leaving the user staring at an idle prompt.
                if self._on_error is not None:
                    try:
                        self._on_error(exc)
                    except Exception as display_error:
                        self._diagnostics.record(level="error", event_name="queue.error_display_failed", message="Could not show queue failure", values={"error": repr(display_error)})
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


