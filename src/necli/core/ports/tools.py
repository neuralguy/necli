from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, TypeVar

from necli.core.models.agent import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolResult


RegisteredToolType = TypeVar("RegisteredToolType")


class ToolCatalog(Protocol):
    """Defines lookup of available tool descriptors"""

    def descriptors(self, *, mode: AgentMode) -> Sequence[ToolDescriptor]:
        """Returns descriptors available in a mode"""

    def get(self, *, name: str) -> ToolDescriptor | None:
        """Return the requested descriptor or absence for an unknown tool"""

    def all_descriptors(self) -> Sequence[ToolDescriptor]:
        """Return every registered descriptor without mode filtering"""


class DynamicToolSource(Protocol[RegisteredToolType]):
    """Defines registration and removal of externally provided tools"""

    def register(self, *, tool: RegisteredToolType) -> None:
        """Register one external tool"""

    def unregister(self, *, name: str) -> RegisteredToolType | None:
        """Remove one external tool"""


class ToolExecutor(Protocol):
    """Defines asynchronous tool execution"""

    async def execute(self, *, call: ToolCall, working_directory: Path) -> ToolResult:
        """Executes a tool call in a working directory"""
