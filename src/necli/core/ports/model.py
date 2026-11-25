from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from necli.core.models.agent import ModelSelection
from necli.core.models.providers import ModelCapabilities
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import ModelEvent
from necli.core.models.tools import ToolDescriptor


class ToolSchemaProvider(Protocol):
    """Projects the active tool catalog into mode-specific neutral contracts"""

    def __call__(self, mode: str = "agent") -> tuple[ToolDescriptor, ...]:
        """Returns enabled descriptors with their effective mode-specific schemas"""


@runtime_checkable
class ModelConversation(Protocol):
    """Defines a streaming model conversation"""

    @property
    def selection(self) -> ModelSelection:
        """Returns the model selected by the conversation"""

    @property
    def capabilities(self) -> ModelCapabilities:
        """Returns the immutable capabilities of the selected model"""

    @property
    def session(self) -> object:
        """Returns the transitional native session used by existing run consumers"""

    def activate(self):
        """Activates the conversation's native request context"""

    def reset(self) -> None:
        """Resets provider history owned by the conversation"""

    def close_pending_calls(self, reason: str) -> int:
        """Closes unmatched native tool calls"""

    def record_tool_results(self, *, results: tuple[dict, ...]) -> None:
        """Record a terminal tool batch without issuing another model request"""

    def events(self, *, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Returns the asynchronous model event stream"""

    async def close(self) -> None:
        """Closes the conversation"""

    async def invoke(self, *, request: ModelRequest) -> ModelEvent:
        """Invokes the model by consuming its normalized event stream"""


@runtime_checkable
class ModelGateway(Protocol):
    """Defines model conversation creation"""

    def open(self, *, selection: ModelSelection) -> ModelConversation:
        """Opens a conversation for a model selection"""

    async def close(self) -> None:
        """Closes model gateway resources"""
