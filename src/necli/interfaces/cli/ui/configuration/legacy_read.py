from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.configuration.settings import UIConfig

_scoped_settings: ContextVar[SettingsPort | None] = ContextVar("terminal_ui_settings", default=None)


class _UnboundSettings:
    """Provide safe defaults but refuse a configuration write without an owner."""

    def get(self, *, key: str, default: Any = None) -> Any:
        return default

    def set_value(self, *, key: str, value: Any) -> None:
        """Reject a write without an invocation"""
        self.set_values(values={key: value})

    def set_values(self, *, values: dict[str, object]) -> None:
        """Reject a grouped update without an invocation"""
        raise RuntimeError("UI settings writes require an explicitly bound invocation")


_UNBOUND_SETTINGS = _UnboundSettings()


def current_ui_settings() -> SettingsPort:
    """Resolve presentation settings for this execution context only."""
    return _scoped_settings.get() or _UNBOUND_SETTINGS


@contextmanager
def use_ui_settings(*, settings: SettingsPort) -> Iterator[None]:
    """Bind terminal presentation to the originating run, restoring on exit."""
    token = _scoped_settings.set(settings)
    try:
        yield
    finally:
        _scoped_settings.reset(token)


class _LegacyRendererRead:
    """Read-only compatibility API for old free-function presentation helpers."""

    def get(self, path: str, default: Any = None) -> Any:
        return UIConfig(settings=current_ui_settings()).get(path=path, default=default)

    def tool(self, name: str, category: str = "") -> dict:
        return UIConfig(settings=current_ui_settings()).tool(name=name, category=category)

    def mcp_display(self, server: str, tool: str) -> dict:
        return UIConfig(settings=current_ui_settings()).mcp_display(server=server, tool=tool)


def ui_for_render() -> _LegacyRendererRead:
    """Return a stateless view; no settings instance is captured between calls."""
    return _LegacyRendererRead()


def is_block_full_for_render(*, block_name: str, compact: bool) -> bool:
    """Read display preferences from this terminal invocation, not persistent globals."""
    key = "display_full_blocks_compact" if compact else "display_full_blocks_full"
    default = [] if compact else ["*"]
    selected = current_ui_settings().get(key=key, default=default)
    if not isinstance(selected, list):
        selected = default
    names = {entry.strip() for entry in selected if isinstance(entry, str)}
    return "*" in names or block_name.strip() in names
