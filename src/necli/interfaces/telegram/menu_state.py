from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from necli.application.frontend.runtime import FrontendRuntimeService
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.telegram.projection import TelegramProjection


@dataclass
class PendingInput:
    """Store one pending user input future and its hint message identifier"""

    future: asyncio.Future
    thread: int = 0
    hint_message_id: int | None = None
    callbacks: dict[str, str | None] = field(default_factory=dict)
    accepts_text: bool = True
    accepts_text_file: bool = False
    delete_reply: bool = False


@dataclass
class TelegramMenuState:
    """Store menu data and background tasks owned by one Telegram frontend"""

    diagnostics: DiagnosticSink
    runtime: FrontendRuntimeService | None = None
    projection: TelegramProjection | None = None
    model_filter: str = ""
    model_entries: list = field(default_factory=list)
    model_generation: str = ""
    model_purpose: str = ""
    stopped_generation: int | None = None
    session_entries: list[dict] = field(default_factory=list)
    session_generation: str = ""
    topic_confirmation: tuple[str, str, int, int] | None = None
    session_page: int = 0
    session_title_query: str = ""
    session_date: date | None = None
    confirmation: tuple | None = None
    compression_prompt_id: int | None = None
    settings_actions: dict[str, Callable[..., Awaitable[None]]] = field(default_factory=dict)
    settings_running: set[str] = field(default_factory=set)
    router_filter: str = ""
    route_pick_for: str | tuple[str, str] | None = None
    pending: PendingInput | None = None
    _tasks: set[asyncio.Task] = field(default_factory=set, init=False, repr=False)
    _closing: bool = field(default=False, init=False, repr=False)

    def spawn(self, *, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Schedule a coroutine and keep its task referenced by this state"""
        if self._closing:
            coro.close()
            raise RuntimeError("Telegram menu state is closing")

        task = asyncio.create_task(coro=coro)
        self._tasks.add(task)
        task.add_done_callback(self._finish_task)
        return task

    async def close(self) -> None:
        """Cancel and await every task owned by this state"""
        if self._closing:
            return

        self._closing = True
        if self.pending is not None and not self.pending.future.done():
            self.pending.future.cancel()

        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _finish_task(self, task: asyncio.Task) -> None:
        """Remove a completed task and record an unexpected failure"""
        self._tasks.discard(task)
        if task.cancelled():
            return

        error = task.exception()
        if error is not None:
            self.diagnostics.record(
                level="ERROR",
                event_name="telegram_menu_task_failed",
                message=f"Telegram background task failed: {error}",
                values={"exception": error},
            )
