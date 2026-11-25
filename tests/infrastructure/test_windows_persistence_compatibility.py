from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.infrastructure.configuration.paths import is_protected_path
from necli.infrastructure.persistence import atomic
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.infrastructure.workspace import git


def test_atomic_replace_retries_only_transient_windows_errors(monkeypatch, tmp_path: Path) -> None:
    """Retry sharing violations and surface the final failure"""
    real_replace = atomic.os.replace
    native_path = type(tmp_path)
    calls = 0

    def replace(*, src, dst):
        """Simulate sharing violations before replacing the actual file"""
        nonlocal calls
        calls += 1
        if calls < 3:
            error = OSError(errno.EACCES, "sharing violation")
            error.winerror = 32
            raise error
        real_replace(src=src, dst=dst)

    target = tmp_path / "settings.json"
    with monkeypatch.context() as patch:
        patch.setattr(atomic.os, "name", "nt")
        patch.setattr(atomic, "Path", native_path)
        patch.setattr(atomic.os, "replace", replace)
        patch.setattr(atomic.time, "sleep", lambda delay: None)
        atomic.atomic_write_text(target, "ok")
    assert calls == 3
    assert target.read_text(encoding="utf-8") == "ok"

    def persistent(*, src, dst):
        """Keep the destination locked across the retry budget"""
        error = OSError(errno.EACCES, "sharing violation")
        error.winerror = 32
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(atomic.os, "name", "nt")
        patch.setattr(atomic, "Path", native_path)
        patch.setattr(atomic.os, "replace", persistent)
        patch.setattr(atomic.time, "sleep", lambda delay: None)
        with pytest.raises(OSError, match="sharing violation"):
            atomic.atomic_write_text(target, "new")


def test_protected_paths_normalize_windows_paths() -> None:
    """Recognize Windows system and secret paths"""
    assert is_protected_path(r"C:\Users\me\project\.env")
    assert is_protected_path(r"C:\Windows\System32\drivers\etc\hosts")
    assert is_protected_path(r"C:\Users\me\.ssh\id_rsa")
    assert not is_protected_path(r"C:\Users\me\project\notes.txt")


@pytest.mark.parametrize("name", ["CON", "nul.txt", "bad:name", "trailing.", "space ", " CON"])
def test_skill_creation_rejects_windows_invalid_names(tmp_path: Path, name: str) -> None:
    """Reject nonportable skill directory names before creating files"""
    repository = FilesystemSkillRepository()
    repository.user_dir = tmp_path / "skills"
    with pytest.raises(ValueError):
        repository.create(name=name, description="", body="content")


def test_skill_creation_allows_case_distinct_names_on_posix(tmp_path: Path) -> None:
    """Preserve case-sensitive skill directories on POSIX"""
    if os.name == "nt":
        pytest.skip("Windows filesystems are normally case insensitive")
    repository = FilesystemSkillRepository()
    repository.user_dir = tmp_path / "skills"
    repository.create(name="Example", description="", body="first")
    repository.create(name="example", description="", body="second")
    assert (repository.user_dir / "Example" / "SKILL.md").read_text().endswith("first\n")
    assert (repository.user_dir / "example" / "SKILL.md").read_text().endswith("second\n")


def test_git_subprocess_decodes_explicit_utf8(monkeypatch) -> None:
    """Decode Git metadata with an explicit portable encoding"""
    captured = {}

    def run(**kwargs):
        """Capture Git invocation encoding options"""
        captured.update(kwargs)
        return subprocess.CompletedProcess(args=kwargs["args"], returncode=0, stdout="café", stderr="")

    monkeypatch.setattr(git.subprocess, "run", run)
    monkeypatch.setattr(git.sys, "platform", "win32")
    assert git._run_git(args=["status"], cwd=".")[1] == "café"
    assert captured["encoding"] == "utf-8"


def test_windows_acl_failure_propagates(monkeypatch, tmp_path: Path) -> None:
    """Propagate failures while determining the credential owner"""
    from necli.infrastructure.persistence import windows_acl

    monkeypatch.setattr(windows_acl.os, "name", "nt")
    failure = subprocess.CalledProcessError(returncode=1, cmd="icacls")
    run = Mock(side_effect=failure)
    monkeypatch.setattr(windows_acl.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        windows_acl.secure_private_path(path=tmp_path / "secret")


def test_windows_acl_uses_sid_and_single_dacl_update(monkeypatch, tmp_path: Path) -> None:
    """Apply one protected DACL for the current user SID"""
    from necli.infrastructure.persistence import windows_acl

    calls = []
    monkeypatch.setattr(windows_acl.os, "name", "nt")
    monkeypatch.setattr(windows_acl.subprocess, "run", lambda **kwargs: subprocess.CompletedProcess(kwargs["args"], 0, b'"user","S-1-5-21-123"'))
    monkeypatch.setattr(windows_acl, "_set_private_dacl", lambda **kwargs: calls.append(kwargs))
    windows_acl.secure_private_path(path=tmp_path, directory=True)
    assert calls == [{"path": tmp_path, "sid": "S-1-5-21-123", "directory": True}]


def test_runtime_file_link_failure_is_actionable(monkeypatch, tmp_path: Path) -> None:
    """Report missing Windows file-symlink privilege explicitly"""
    source = tmp_path / "runtime"
    source.write_text("live")
    monkeypatch.setattr(git.sys, "platform", "win32")
    monkeypatch.setattr(git.os, "symlink", Mock(side_effect=OSError("privilege")))
    with pytest.raises(git.WorkspaceSetupError, match="Developer Mode"):
        git._link_runtime_target(source, tmp_path / "link")


def test_runtime_junction_does_not_decode_oem_output(monkeypatch, tmp_path: Path) -> None:
    """Avoid decoding unused OEM junction output"""
    source = tmp_path / "runtime"
    source.mkdir()
    monkeypatch.setattr(git.sys, "platform", "win32")
    monkeypatch.setattr(git.os, "symlink", Mock(side_effect=OSError("privilege")))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b'\x82', b''))
    monkeypatch.setattr(git.subprocess, "run", run)
    assert git._link_runtime_target(source, tmp_path / "link")
    assert "encoding" not in run.call_args.kwargs
    assert "text" not in run.call_args.kwargs


def test_posix_protected_paths_preserve_case_and_backslashes() -> None:
    """Keep native POSIX path syntax and case semantics"""
    if os.name == "nt":
        pytest.skip("POSIX path semantics")
    assert not is_protected_path("/ETC/example")
    assert not is_protected_path(r"/tmp/ordinary\.ssh\id_rsa")
    assert not is_protected_path("/tmp/.ENV")
    assert is_protected_path("/tmp/.ssh/id_rsa")


def test_auth_secures_parent_before_writing(monkeypatch, tmp_path: Path) -> None:
    """Restrict inherited access before writing credentials"""
    from necli.infrastructure.providers.chatgpt import auth

    target = tmp_path / "credentials.json"
    events = []
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", target)
    monkeypatch.setattr(auth.os, "name", "nt")
    monkeypatch.setattr(auth, "secure_private_path", lambda **kwargs: events.append(("acl", kwargs["path"])))
    monkeypatch.setattr(auth, "atomic_write_json", lambda **kwargs: events.append(("write", kwargs["path"])))
    auth.save_chatgpt_auth({"access_token": "secret"})
    assert events == [("acl", tmp_path), ("write", target), ("acl", target)]


def test_telegram_existing_files_secured_before_sqlite_open(monkeypatch, tmp_path: Path) -> None:
    """Restrict existing token database files before SQLite opens them"""
    from types import SimpleNamespace

    from necli.infrastructure.persistence import telegram_pool

    database = tmp_path / "pool.sqlite3"
    sidecar = tmp_path / "pool.sqlite3-wal"
    database.touch()
    sidecar.touch()
    events = []
    monkeypatch.setattr(telegram_pool, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(telegram_pool, "secure_private_path", lambda **kwargs: events.append(kwargs["path"]))
    monkeypatch.setattr(telegram_pool.sqlite3, "connect", Mock(side_effect=RuntimeError("stop before open")))
    with pytest.raises(RuntimeError, match="stop before open"):
        telegram_pool.SqliteTelegramPool(directory=tmp_path)
    assert events == [tmp_path, database, sidecar]


def test_auth_parent_acl_failure_prevents_write(monkeypatch, tmp_path: Path) -> None:
    """Never write credentials after parent access restriction fails"""
    from necli.infrastructure.providers.chatgpt import auth

    target = tmp_path / "credentials.json"
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", target)
    monkeypatch.setattr(auth.os, "name", "nt")
    monkeypatch.setattr(auth, "secure_private_path", Mock(side_effect=OSError("denied")))
    with pytest.raises(OSError, match="denied"):
        auth.save_chatgpt_auth({"access_token": "secret"})
    assert not target.exists()
