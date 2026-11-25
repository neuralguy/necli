from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from necli.core.models.permission import PermissionRequest
from necli.core.models.tools import ToolDescriptor


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """Bind a descriptor to execution and permission behavior

    Availability and mode schema callbacks are queries without side effects
    """

    descriptor: ToolDescriptor
    handler: Callable[..., Any]
    permission_assessor: Callable[..., PermissionRequest]
    permission_required: bool = True
    strict_schema: bool = True
    mode_schema: Callable[..., dict[str, Any]] | None = None
    available: Callable[[], bool] | None = None
    prepare: Callable[..., Any] | None = None
    requires_unrestricted_filesystem: bool = False


class ToolRegistry:
    """Store registered tools and track schema-relevant changes"""

    def __init__(self) -> None:
        """Initialize an empty registration collection"""
        self._tools: dict[str, RegisteredTool] = {}
        self.generation = 0

    def register(self, *, tool: RegisteredTool) -> None:
        """Register or replace a tool"""
        self._tools[tool.descriptor.name] = tool
        self.generation += 1

    def unregister(self, *, name: str) -> RegisteredTool | None:
        """Remove a tool by name"""
        tool = self._tools.pop(name, None)

        if tool is not None:
            self.generation += 1

        return tool

    def get(self, *, name: str) -> RegisteredTool | None:
        """Return a registered tool by name"""
        return self._tools.get(name)

    def values(self):
        """Return registered tool values"""
        return self._tools.values()

    def __iter__(self) -> Iterator[str]:
        """Iterate over registered tool names"""
        return iter(self._tools)

    def __contains__(self, name: object) -> bool:
        """Report whether a tool name is registered"""
        return name in self._tools

    def names(self) -> tuple[str, ...]:
        """Return registered tool names"""
        return tuple(self._tools)

    def all_descriptors(self) -> tuple:
        """Return every registered descriptor without mode filtering"""
        return tuple(tool.descriptor for tool in self._tools.values())

    def copy(self) -> ToolRegistry:
        """Return an independent registry containing the same registrations"""
        copied = ToolRegistry()
        copied._tools.update(self._tools)
        copied.generation = self.generation
        return copied
