from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramNotFound,
    TelegramRetryAfter,
)
from aiogram.types import InputRichBlockThinking, InputRichMessage

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.telegram.rich_format import Answer, rich_answer

T = TypeVar("T")
RICH_REJECTED = (TelegramBadRequest, TelegramEntityTooLarge, TelegramNotFound)


async def with_flood_wait(*, operation: Callable[[], Awaitable[T]]) -> T:
    """Retry explicitly rejected requests without replaying ambiguous deliveries"""
    for _ in range(2):
        try:
            return await operation()
        except TelegramRetryAfter as error:
            await asyncio.sleep(delay=error.retry_after)

    return await operation()


@dataclass(slots=True)
class Draft:
    """Track the latest snapshot independently of persistent Telegram messages"""

    id: int
    generation: int
    status: str = ""
    text: str = ""
    pending: bool = False
    visible: bool = False
    stopped: bool = False
    can_stop: bool = False
    refresh: asyncio.TimerHandle | None = None
    last_render: tuple[InputRichMessage, bool] | None = None

    def render(self) -> InputRichMessage:
        """Keep the progress placeholder out of any persistent response"""
        if self.text:
            pages, _ = rich_answer(text=self.text, draft=True)
            return pages[0]

        return InputRichMessage(blocks=[InputRichBlockThinking(text=self.status)], skip_entity_detection=True)


@dataclass(frozen=True, slots=True)
class ToolMessage:
    """Queue the complete tool exchange and the thread where it ran"""

    call: ToolCall
    result: ToolResult
    thread_id: int | None = None


@dataclass(frozen=True, slots=True)
class FinalAnswer:
    """Queue canonical text and its destination independently of the wire format"""

    answer: Answer
    thread_id: int | None = None
