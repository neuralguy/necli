import contextvars
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from stat import S_ISDIR, S_ISREG

_working_dir_var: contextvars.ContextVar[str] = contextvars.ContextVar("necli_working_dir")
_working_dir_var.set(os.getcwd())
_sandbox_roots: contextvars.ContextVar[tuple[Path, ...] | None] = contextvars.ContextVar("sandbox_roots", default=None)


class SandboxDenied(PermissionError):
    """Report that an agent tool cannot use a requested filesystem resource"""


@contextmanager
def use_sandbox(*, roots: tuple[Path, ...] | None) -> Generator[None, None, None]:
    """Limit path resolution in the current execution context"""
    token = _sandbox_roots.set(roots)

    try:
        yield
    finally:
        _sandbox_roots.reset(token)


def sandbox_roots() -> tuple[Path, ...] | None:
    """Return the active roots shared by native tools and shell launchers"""
    return _sandbox_roots.get()


def checked_path(*, path: Path) -> Path:
    """Resolve symlinks and reject paths or special files outside the native tool policy"""
    roots = sandbox_roots()

    if roots is None:
        return path

    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise SandboxDenied(f"[sandbox] Cannot resolve path: {path}: {error}") from error

    if not any(resolved.is_relative_to(root) for root in roots):
        raise SandboxDenied(f"[sandbox] Access outside allowed folders: {path}")

    try:
        mode = resolved.stat().st_mode
    except FileNotFoundError:
        return resolved

    if not (S_ISDIR(mode) or S_ISREG(mode)):
        raise SandboxDenied(f"[sandbox] Not a regular file or directory: {path}")

    return resolved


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

    if sandbox_roots() is None:
        candidate = Path(os.path.normpath(expanded_path))
    else:
        candidate = Path(expanded_path)

    resolved = checked_path(path=candidate)

    if resolved.exists() or candidate.suffix or candidate.name.startswith("."):
        return resolved

    allowed_extensions = None
    if extensions is not None:
        allowed_extensions = {extension.lower() for extension in extensions}

    try:
        parent = checked_path(path=candidate.parent)
        files = []

        for child in parent.iterdir():
            if not child.name.casefold().startswith(f"{candidate.name}.".casefold()):
                continue

            if allowed_extensions is not None and child.suffix.lower() not in allowed_extensions:
                continue

            try:
                target = checked_path(path=child)
            except SandboxDenied:
                continue

            if target.is_file():
                files.append(child)
    except OSError:
        return resolved

    if not files:
        return resolved

    return checked_path(path=min(
        files,
        key=lambda child: (child.stem != candidate.name, child.name.casefold()),
    ))
