"""Manage task-local working directories and workspace-relative paths

Objects:
    _working_dir_var - Stores the working directory independently for each asynchronous task context

Functions:
    set_working_dir - Sets the working directory in the current task context
    use_working_dir - Temporarily replaces the working directory in the current task context
    get_working_dir - Returns the working directory from the current task context
    resolve_path - Expands and resolves a path against the current working directory
"""

import contextvars
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_working_dir_var: contextvars.ContextVar[str] = contextvars.ContextVar("necli_working_dir")
_working_dir_var.set(os.getcwd())


def set_working_dir(path: str) -> None:
    """Set the working directory in the current task context"""
    _working_dir_var.set(path)


@contextmanager
def use_working_dir(path: str) -> Generator[None, None, None]:
    """Temporarily replace the working directory in the current task context"""
    token = _working_dir_var.set(path)
    try:
        yield
    finally:
        _working_dir_var.reset(token)


def get_working_dir() -> str:
    """Return the working directory from the current task context"""
    return _working_dir_var.get()


def resolve_path(path: str, *, extensions: tuple[str, ...] | None = None) -> Path:
    """Expand and resolve a path against the current working directory"""
    expanded_path = os.path.expandvars(os.path.expanduser(path))
    if not os.path.isabs(expanded_path):
        expanded_path = os.path.join(get_working_dir(), expanded_path)

    candidate = Path(os.path.normpath(expanded_path))
    if candidate.exists() or candidate.suffix:
        return candidate

    allowed_extensions = None
    if extensions is not None:
        allowed_extensions = {extension.lower() for extension in extensions}

    try:
        matches = [
            child
            for child in candidate.parent.iterdir()
            if child.is_file()
            and child.name.startswith(f"{candidate.name}.")
            and (allowed_extensions is None or child.suffix.lower() in allowed_extensions)
        ]
    except OSError:
        return candidate

    if not matches:
        return candidate

    return min(
        matches,
        key=lambda child: (child.stem != candidate.name, child.name.casefold()),
    )
