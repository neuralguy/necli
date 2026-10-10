from __future__ import annotations

from collections.abc import Callable

from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, HumanMessage, SystemMessage
from necli.core.models.providers import ModelCapabilities
from necli.core.ports.model import ModelGateway


class ApiSession:
    """Store neutral messages and image state for one selected model"""

    def __init__(
        self,
        *,
        provider_id: str,
        model_id: str,
        gateway: ModelGateway,
        read_images: Callable[..., list[dict]] | None = None,
    ) -> None:
        """Create application conversation state with its required gateway"""
        self.provider_id = provider_id
        self.model_id = model_id
        self.gateway = gateway
        self.read_images = read_images
        self.messages: list = []
        self.request_count = 0
        self.image_fallback = False
        self.image_description_cache: dict[str, str] = {}

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return capabilities from a conversation opened for this selection"""
        conversation = self.gateway.open(
            selection=ModelSelection(provider_id=self.provider_id, model_id=self.model_id)
        )
        return conversation.capabilities

    def add_system(self, content: str, compressed: bool = False) -> None:
        """Append a system message, optionally marking it as compressed"""
        kwargs = None

        if compressed:
            kwargs = {"compressed": True}
        self.messages.append(SystemMessage(content=content, additional_kwargs=kwargs))

    def add_user(self, content: str, synthetic: bool = False) -> None:
        """Append a user message with optional synthetic provenance"""
        kwargs = {"content": content}

        if synthetic:
            kwargs["additional_kwargs"] = {"synthetic": True}

        self.messages.append(HumanMessage(**kwargs))

    def add_assistant(
        self, content: str, tool_calls: list | None = None, reasoning_content: str = ""
    ) -> None:
        """Append an assistant message with optional tool calls and reasoning"""
        kwargs = {"content": content}

        if tool_calls:
            kwargs["tool_calls"] = tool_calls

        if reasoning_content:
            kwargs["additional_kwargs"] = {"reasoning_content": reasoning_content}

        self.messages.append(AIMessage(**kwargs))
