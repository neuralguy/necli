"""Store Telegram menu state and track asynchronous menu tasks

Objects:
    MENU: Stores process-scoped Telegram menu state
    _TASKS: Keeps asynchronous Telegram tasks referenced until completion

Classes:
    PendingInput: Stores a pending input future and its hint message identifier
    TelegramMenuState: Stores mutable state shared by Telegram menu handlers

Functions:
    _finish_task: Removes a completed task and reports failures
    spawn: Schedules a Telegram coroutine and tracks its task
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from commands.interactive_state import InteractiveState
from config.logger import logger


@dataclass
class PendingInput:
    """Store one pending user input future and its hint message identifier"""

    future: asyncio.Future
    hint_message_id: int | None = None


@dataclass
class TelegramMenuState:
    """Store mutable state shared by Telegram menu handlers"""

    cli_state: InteractiveState | None = None
    model_filter: str = ""
    model_entries: list = field(default_factory=list)
    router_filter: str = ""
    route_pick_for: str | tuple[str, str] | None = None
    pending: PendingInput | None = None


MENU = TelegramMenuState()
_TASKS: set[asyncio.Task] = set()


def _finish_task(task: asyncio.Task) -> None:
    """Remove a completed task and report its failure"""
    _TASKS.discard(task)

    if task.cancelled():
        return

    try:
        task.result()
    except Exception as error:
        logger.opt(exception=True).warning(f"Telegram background task failed: {error}")


def spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """Schedule a Telegram coroutine and keep its task referenced"""
    task = asyncio.create_task(coro=coro)
    _TASKS.add(task)
    task.add_done_callback(_finish_task)
    return task
