from collections.abc import Callable
from typing import Protocol

from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, BaseMessage
from necli.core.ports.events import EventSink


class ModelAccess(Protocol):
    """Supply tool schemas and normalized provider responses"""

    def schemas(self, *, mode: str) -> list[dict]:
        """Return tool schemas for the requested execution mode"""
        ...

    async def request(
        self,
        *,
        selection: ModelSelection,
        messages: list[BaseMessage],
        tools: list[dict],
        on_chunk: Callable[[str], None] | None = None,
        event_sink: EventSink | None = None,
        generation_options: dict | None = None,
    ) -> AIMessage:
        """Execute a model request with optional cumulative text delivery"""
        ...
