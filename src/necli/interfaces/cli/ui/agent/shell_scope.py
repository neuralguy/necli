from __future__ import annotations

from contextvars import ContextVar, Token
from typing import TYPE_CHECKING

from rich.console import Console

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

_active_shell: ContextVar["Shell | None"] = ContextVar("terminal_presentation_shell", default=None)


def get_shell() -> Shell | None:
    """Return the Shell owned by this execution context, never another run."""
    return _active_shell.get()


def bind_shell(*, shell: Shell) -> Token:
    """Bind the newly built shell; the caller must reset the returned token."""
    return _active_shell.set(shell)


def reset_shell(*, token: Token) -> None:
    """Release only this context's shell on terminal shutdown."""
    _active_shell.reset(token)


def print_static(*, renderable) -> None:
    """Render startup text even before an interactive Shell exists."""
    shell = get_shell()
    if shell is not None:
        shell.print_static(renderable=renderable)
    else:
        Console().print(renderable)


def ensure_static_blank() -> None:
    """Separate scrollback output where an active Shell is available."""
    shell = get_shell()
    if shell is not None:
        shell.ensure_static_blank()
