from copy import deepcopy
from dataclasses import replace

from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


class RegistryToolCatalog:
    """Project registrations without mutating canonical schemas"""

    def __init__(self, *, registry: ToolRegistry, settings: SettingsPort) -> None:
        """Store explicit catalog dependencies"""
        self.registry = registry
        self.settings = settings

    def get(self, *, name: str) -> ToolDescriptor | None:
        """Return the canonical descriptor even when disabled"""
        tool = self.registry.get(name=name)

        if tool is None:
            return None

        return replace(tool.descriptor, input_schema=deepcopy(x=dict(tool.descriptor.input_schema)))

    def all_descriptors(self) -> tuple[ToolDescriptor, ...]:
        """Return canonical descriptors without availability or mode filtering"""
        return tuple(
            replace(tool.descriptor, input_schema=deepcopy(x=dict(tool.descriptor.input_schema)))
            for tool in self.registry.values()
        )

    def is_enabled(self, *, name: str) -> bool:
        """Apply persisted disabled names while honoring always-enabled policy"""
        descriptor = self.get(name=name)

        if descriptor is None:
            return False

        return descriptor.policy.always_enabled or name not in self.settings.get(key="disabled_tools", default=[])

    def descriptors(self, *, mode: AgentMode) -> tuple[ToolDescriptor, ...]:
        """Return isolated effective schemas for enabled available tools"""
        descriptors = []

        for tool in self.registry.values():
            if not self.is_enabled(name=tool.descriptor.name) or mode not in tool.descriptor.policy.allowed_modes:
                continue

            if mode == AgentMode.SWARM and tool.descriptor.name not in {"read", "grep", "shell", "subagent", "plan", "poll", "tasks", "finish"}:
                continue

            if tool.available is not None and not tool.available():
                continue

            schema = tool.descriptor.input_schema

            if tool.mode_schema is not None:
                schema = tool.mode_schema(mode=mode.value)

            descriptors.append(replace(tool.descriptor, input_schema=deepcopy(x=dict(schema))))

        return tuple(descriptors)
