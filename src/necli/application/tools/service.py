from necli.core.ports.settings import SettingsPort
from necli.core.ports.tools import ToolCatalog


class ToolService:
    """Own tool listing and enabled-state configuration operations"""

    def __init__(self, *, catalog: ToolCatalog, settings: SettingsPort):
        """Store catalog and settings dependencies"""
        self.catalog = catalog
        self.settings = settings

    def list_tools(self) -> list[dict[str, object]]:
        """List registered tool information for configuration menus"""
        disabled = self.settings.get(key="disabled_tools", default=[])
        return [
            {
                "name": descriptor.name,
                "description": " ".join(descriptor.description.split()).split(". ", 1)[0],
                "enabled": descriptor.policy.always_enabled or descriptor.name not in disabled,
            }
            for descriptor in sorted(self.catalog.all_descriptors(), key=lambda item: item.name)
        ]

    def is_enabled(self, *, name: str) -> bool:
        """Report whether a tool is enabled"""
        descriptor = self.catalog.get(name=name)

        if descriptor is None:
            return False

        disabled = self.settings.get(key="disabled_tools", default=[])
        return descriptor.policy.always_enabled or name not in disabled

    def set_enabled(self, *, name: str, enabled: bool) -> None:
        """Change whether a tool is enabled"""
        disabled = set(self.settings.get(key="disabled_tools", default=[]))
        descriptor = self.catalog.get(name=name)

        if enabled or (descriptor is not None and descriptor.policy.always_enabled):
            disabled.discard(name)
        else:
            disabled.add(name)

        self.settings.set_value(key="disabled_tools", value=sorted(disabled))
