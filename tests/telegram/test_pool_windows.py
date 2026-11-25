import builtins
import errno
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.infrastructure.persistence import telegram_pool


def test_windows_pool_import_and_locking(monkeypatch, tmp_path):
    """Load the Windows adapter and request a nonblocking lock at file start"""
    original_import = builtins.__import__
    locking = Mock()

    def platform_import(name, globals=None, locals=None, fromlist=(), level=0):
        """Provide Windows platform imports and reject POSIX locking"""

        if name == "fcntl":
            raise AssertionError("POSIX locking imported on Windows")

        if name == "os":
            return SimpleNamespace(name="nt")

        if name == "msvcrt":
            return SimpleNamespace(locking=locking, LK_NBLCK=2)

        return original_import(name=name, globals=globals, locals=locals, fromlist=fromlist, level=level)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", platform_import)
        module = runpy.run_path(path_name=telegram_pool.__file__)

    repository = object.__new__(module["SqliteTelegramPool"])
    repository._directory = tmp_path
    handle = repository._lock(bot_id=123)

    try:
        assert handle is not None
        locking.assert_called_once_with(handle.fileno(), 2, 1)
        assert handle.tell() == 0
    finally:
        if handle is not None:
            handle.close()


@pytest.mark.parametrize("error_code", [errno.EACCES, errno.EAGAIN, errno.EIO])
def test_windows_lock_contention_and_errors(monkeypatch, tmp_path, error_code):
    """Treat contention as unavailable and propagate unrelated lock failures"""
    repository = telegram_pool.SqliteTelegramPool(directory=tmp_path)
    locking = Mock(side_effect=OSError(error_code, "Lock failed"))
    monkeypatch.setattr(telegram_pool, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(telegram_pool, "msvcrt", SimpleNamespace(locking=locking, LK_NBLCK=2), raising=False)

    if error_code == errno.EIO:
        with pytest.raises(OSError) as caught:
            repository._lock(bot_id=123)

        assert caught.value.errno == errno.EIO
    else:
        assert repository._lock(bot_id=123) is None
