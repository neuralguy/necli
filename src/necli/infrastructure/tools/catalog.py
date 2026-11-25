from copy import deepcopy
from dataclasses import replace

from necli.application.sandbox import SandboxMode, SandboxSettings
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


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

    def descriptors(self, *, mode: AgentMode, exclude: str | None = None) -> tuple[ToolDescriptor, ...]:
        """Return isolated effective schemas, excluding a tool already found unavailable"""
        disabled = self.settings.get(key="disabled_tools", default=[])
        descriptors = []

        for tool in self.registry.values():
            name = tool.descriptor.name

            if name == exclude or (not tool.descriptor.policy.always_enabled and name in disabled):
                continue

            descriptor = self.available_descriptor(tool=tool, mode=mode)

            if descriptor is not None:
                descriptors.append(replace(descriptor, input_schema=deepcopy(x=dict(descriptor.input_schema))))

        return tuple(descriptors)
