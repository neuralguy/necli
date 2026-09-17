"""Public tool facade with lazy imports. Importing a lightweight helper must not initialize the full tool registry."""

from __future__ import annotations

from importlib import import_module

_LAZY = {
    "ToolCall": ("tools.runtime.models", "ToolCall"),
    "ToolResult": ("tools.runtime.models", "ToolResult"),
    "execute_call": ("tools.runtime.registry", "execute_call"),
    "get_working_dir": ("agent.workspace", "get_working_dir"),
    "set_working_dir": ("agent.workspace", "set_working_dir"),
}


def __getattr__(name: str):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(name)
    module_name, attr = target
    value = getattr(import_module(module_name), attr)
    globals()[name] = value
    return value


__all__ = list(_LAZY)
