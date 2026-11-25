from __future__ import annotations

from typing import Any

from necli.core.ports.settings import SettingsPort


class UIConfig:
    """Access the appearance resolved by the owning settings adapter"""

    def __init__(self, *, settings: SettingsPort) -> None:
        """Bind appearance reads and writes to the originating invocation"""
        self._settings = settings

    def get(self, *, path: str, default: Any = None) -> Any:
        """Read an inherited appearance value without renderer-owned defaults"""
        return self._settings.get(key=path, default=default)

    def set(self, *, path: str, value: Any) -> None:
        """Persist a local appearance override through its owning adapter"""
        self._settings.set_value(key=path, value=value)

    def tool(self, *, name: str, category: str = "") -> dict[str, str]:
        """Overlay named tool metadata on the configured generic category"""
        tools = self.get(path="tools")
        metadata = dict(tools["_default"])
        metadata["label"] = name.replace("_", " ").title()

        if name not in tools:
            metadata.update(self.get(path="tool_categories").get(category, {}))

        metadata.update(tools.get(name, {}))
        return metadata

    def mcp_display(self, *, server: str, tool: str) -> dict[str, str]:
        """Resolve configured MCP labels and symbols"""
        metadata = self.tool(name="_mcp")
        metadata["label"] = metadata["label"].replace("{server}", server).replace("{tool}", tool)
        return metadata
