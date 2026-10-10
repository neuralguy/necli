from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Protocol

from necli.interfaces.cli.ui.agent.render_store import RenderStore


class CliAgentProjection(Protocol):
    """Structural rendering contract; never imports the concrete event dispatcher."""

    static_capture: Any
    console_printed_any: bool
    replay_active: bool
    welcome_capture: str | None
    expanded_preview: bool
    render_store: RenderStore
    plan_panel: Any
    latex_converter: Callable[[str], str] | None


_CLI_PROJECTION: ContextVar[CliAgentProjection | None] = ContextVar(
    "cli_agent_projection", default=None
)


@contextmanager
def use_cli_projection(projection: CliAgentProjection) -> Iterator[CliAgentProjection]:
    """Bind a CLI projection for the lifetime of a context manager"""
    token: Token = _CLI_PROJECTION.set(projection)

    try:
        yield projection
    finally:
        _CLI_PROJECTION.reset(token)


def get_cli_projection() -> CliAgentProjection | None:
    """Return the projection bound to the current execution context"""
    return _CLI_PROJECTION.get()


def latex_converter_for_render() -> Callable[[str], str] | None:
    """Read only the current CLI projection's converter, never a global parser."""
    projection = get_cli_projection()
    return None if projection is None else projection.latex_converter
