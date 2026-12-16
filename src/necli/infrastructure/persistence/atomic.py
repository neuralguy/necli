from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextlib.contextmanager
def lock_file(*, path: Path) -> Iterator[None]:
    """Serialize writers across processes using a stable lock file"""
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open(mode="a+b") as stream:
        if os.name == "nt":
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)

        yield


def sync_directory(*, directory: Path) -> None:
    """Synchronize directory entries on supported systems"""
    if os.name == "nt":
        return

    descriptor = os.open(path=directory, flags=os.O_RDONLY)

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write_bytes(*, path: Path | str, data: bytes) -> None:
    """Replace a file atomically after writing the complete byte sequence"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    with contextlib.suppress(OSError):
        existing_mode = stat.S_IMODE(target.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        if existing_mode is not None:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, existing_mode)
            else:
                os.chmod(tmp_name, existing_mode)
        with os.fdopen(fd, "wb") as fh:
            # Ownership of fd has moved to the file object. Mark it invalid so
            # the exception path does not attempt to close it twice
            fd = -1
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "nt":
            for delay in (0.02, 0.04, 0.08, 0.16):
                try:
                    os.replace(src=tmp_name, dst=target)
                    return
                except OSError as error:
                    if getattr(error, "winerror", None) not in {5, 32, 33}:
                        raise

                    time.sleep(delay)

        os.replace(src=tmp_name, dst=target)
    except BaseException:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_text(path: Path | str, text: str, *, encoding: str = "utf-8") -> None:
    """Replace a text file atomically using its declared encoding"""
    atomic_write_bytes(path=path, data=text.encode(encoding=encoding))


def atomic_write_json(path: Path | str, data: Any, *, indent: int = 2) -> None:
    """Serialize JSON and replace its destination atomically"""
    atomic_write_text(
        path=path,
        text=json.dumps(data, ensure_ascii=False, indent=indent),
    )
