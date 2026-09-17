"""Provides the lazily loaded interactive agent entry point.

Functions:
    __getattr__ - Loads the interactive agent entry point for command modules
"""

from importlib import import_module


def __getattr__(name: str):
    """Loads the interactive agent entry point on first attribute access"""
    if name != "run_agent_interactive":
        raise AttributeError(name)

    value = import_module("agent.loop").run_agent_interactive
    globals()[name] = value
    return value
