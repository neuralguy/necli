from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import replace
from functools import partial
from typing import TypeVar

from necli.application.sandbox import SandboxMode, SandboxSettings
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolResult
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.tools.mcp_search import (
    MCP_SEARCH_NAME,
    MCPToolRegistration,
    create_mcp_search_tool,
    ranked_matches,
    server_summaries,
)
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry

ToolRegistration = TypeVar("ToolRegistration", bound=RegisteredTool)


def _copy_descriptor(*, descriptor: ToolDescriptor) -> ToolDescriptor:
    """Isolate the local and model-facing schemas from registry mutations"""
    model_schema = descriptor.model_input_schema

    if model_schema is not None:
        model_schema = deepcopy(x=dict(model_schema))

    return replace(
        descriptor,
        input_schema=deepcopy(x=dict(descriptor.input_schema)),
        model_input_schema=model_schema,
    )


class RegistryToolCatalog:
    """Project registrations without mutating canonical schemas"""

    def __init__(self, *, registry: ToolRegistry, settings: SettingsPort, turn_mode: AgentMode | None = None) -> None:
        """Bind MCP discovery only for a private main-turn registry"""
        self.registry = registry
        self.settings = settings
        self._turn_mode = turn_mode
        self._pending_mcp: set[str] = set()
        self._revealed_mcp: set[str] = set()

        if turn_mode is not None:
            registry.register(tool=create_mcp_search_tool(handler=partial(self._search_mcp, mode=turn_mode)))

    def get(self, *, name: str) -> ToolDescriptor | None:
        """Return the canonical descriptor even when disabled"""
        tool = self.registry.get(name=name)

        if tool is None:
            return None

        return _copy_descriptor(descriptor=tool.descriptor)

    def all_descriptors(self) -> tuple[ToolDescriptor, ...]:
        """Return canonical descriptors without availability or mode filtering"""
        return tuple(_copy_descriptor(descriptor=tool.descriptor) for tool in self.registry.values())

    def is_enabled(self, *, name: str) -> bool:
        """Apply persisted disabled names while honoring always-enabled policy"""
        tool = self.registry.get(name=name)

        if tool is None:
            return False

        return tool.descriptor.policy.always_enabled or name not in self.settings.get(key="disabled_tools", default=[])

    def available_descriptor(self, *, tool: RegisteredTool, mode: AgentMode) -> ToolDescriptor | None:
        """Resolve a mode-specific descriptor for an enabled tool without copying its schema"""
        if mode not in tool.descriptor.policy.allowed_modes:
            return None

        return self._project_descriptor(tool=tool, mode=mode)

    def _project_descriptor(self, *, tool: RegisteredTool, mode: AgentMode) -> ToolDescriptor | None:
        """Check live availability and resolve the schema for the supplied mode"""
        if tool.requires_unrestricted_filesystem:
            try:
                if SandboxSettings.load(settings=self.settings).mode is not SandboxMode.ALL:
                    return None
            except ValueError:
                return None

        if tool.available is not None and not tool.available():
            return None

        if tool.mode_schema is not None:
            return replace(tool.descriptor, input_schema=tool.mode_schema(mode=mode.value))

        return tool.descriptor

    def _available_tools(self, *, tools: Iterable[ToolRegistration], mode: AgentMode) -> Iterator[tuple[ToolRegistration, ToolDescriptor]]:
        """Filter registrations using their enabled state and effective availability"""
        disabled = self.settings.get(key="disabled_tools", default=[])

        for tool in tools:
            if not tool.descriptor.policy.always_enabled and tool.descriptor.name in disabled:
                continue

            descriptor = self.available_descriptor(tool=tool, mode=mode)

            if descriptor is not None:
                yield tool, descriptor

    def _searchable_mcp(self, *, mode: AgentMode) -> list[MCPToolRegistration]:
        """Collect only MCP registrations available for the supplied mode"""
        tools = (tool for tool in self.registry.values() if isinstance(tool, MCPToolRegistration))
        return [tool for tool, _ in self._available_tools(tools=tools, mode=mode)]

    async def _search_mcp(self, *, call: ToolCall, mode: AgentMode) -> ToolResult:
        """Stage matching tools for the next model request without calling their servers"""
        names = ranked_matches(
            tools=self._searchable_mcp(mode=mode),
            query=call.args["query"],
            server=call.args.get("server"),
        )
        self._pending_mcp.update(names)
        output = "No MCP tools matched. Try a shorter query or a different server ID"

        if names:
            output = "Matched MCP tools:\n" + "\n".join(names)

        return ToolResult(name=call.tool_name, status="ok", output=output, command=call.command)

    def _is_visible(self, *, tool: RegisteredTool, searching: bool) -> bool:
        """Apply the same discovery condition to native schemas and execution"""
        name = tool.descriptor.name

        if name == MCP_SEARCH_NAME:
            return searching

        return not searching or not isinstance(tool, MCPToolRegistration) or name in self._revealed_mcp

    def is_visible(self, *, tool: RegisteredTool, mode: AgentMode) -> bool:
        """Resolve visibility without projecting unrelated built-in tools"""
        if self._turn_mode is None or (not isinstance(tool, MCPToolRegistration) and tool.descriptor.name != MCP_SEARCH_NAME):
            return True

        searching = len({item.server_id for item in self._searchable_mcp(mode=mode)}) > 1
        return self._is_visible(tool=tool, searching=searching)

    def _visible_descriptors(self, *, mode: AgentMode, exclude: str | None = None) -> Iterator[ToolDescriptor]:
        """Project visible entries and include server summaries on the search descriptor"""
        tools = tuple(self._available_tools(
            tools=(tool for tool in self.registry.values() if tool.descriptor.name != exclude), mode=mode,
        ))
        summaries = []

        if self._turn_mode is not None:
            summaries = server_summaries(tools=(tool for tool, _ in tools if isinstance(tool, MCPToolRegistration)))

        searching = len(summaries) > 1

        for tool, descriptor in tools:
            if not self._is_visible(tool=tool, searching=searching):
                continue

            if descriptor.name == MCP_SEARCH_NAME:
                servers = "\n".join(summaries)
                descriptor = replace(descriptor, description=f"{descriptor.description}\n\nAvailable MCP servers:\n{servers}")

            yield descriptor

    def available_names(self, *, mode: AgentMode, exclude: str | None = None) -> tuple[str, ...]:
        """List visible names for errors without releasing pending search results"""
        return tuple(descriptor.name for descriptor in self._visible_descriptors(mode=mode, exclude=exclude))

    def descriptors(self, *, mode: AgentMode) -> tuple[ToolDescriptor, ...]:
        """Release search results and return isolated schemas for a model request"""
        self._revealed_mcp.update(self._pending_mcp)
        self._pending_mcp.clear()
        return tuple(_copy_descriptor(descriptor=descriptor) for descriptor in self._visible_descriptors(mode=mode))
