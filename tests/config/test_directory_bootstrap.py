from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from necli.infrastructure.configuration import paths


def _seed_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "bundled-agents"
    source.mkdir()
    (source / "starter.txt").write_text("template", encoding="utf-8")
    destination = tmp_path / "user-data"
    monkeypatch.setattr(paths, "BASE_DIR", destination)
    monkeypatch.setattr(paths, "SESSIONS_DIR", destination / "sessions")
    monkeypatch.setattr(paths, "USER_SKILLS_DIR", destination / "skills" / "user")
    monkeypatch.setattr(paths, "SUBAGENTS_DIR", destination / "subagents")
    monkeypatch.setattr(paths, "resource_path", lambda *parts: source)
    return source, destination


def test_directory_bootstrap_seeds_agents_and_preserves_user_changes(monkeypatch, tmp_path):
    _source, destination = _seed_fixture(monkeypatch, tmp_path)
    reported = []
    paths.ensure_dirs(on_warning=reported.append)
    assert (destination / "agents" / "starter.txt").read_text(encoding="utf-8") == "template"
    assert (destination / "sessions").is_dir()
    assert (destination / "skills" / "user").is_dir()
    assert (destination / "subagents").is_dir()
    (destination / "agents" / "starter.txt").write_text("customized", encoding="utf-8")
    paths.ensure_dirs(on_warning=reported.append)
    assert (destination / "agents" / "starter.txt").read_text(encoding="utf-8") == "customized"
    assert reported == []


def test_seed_failure_uses_only_passed_callback(monkeypatch, tmp_path):
    _seed_fixture(monkeypatch, tmp_path)

    def raise_copy(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr(paths.shutil, "copytree", raise_copy)
    first, second = [], []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        paths.ensure_dirs(on_warning=first.append)
        paths.ensure_dirs(on_warning=second.append)
    assert len(first) == len(second) == 1
    assert "disk is full" in first[0]
    assert "disk is full" in second[0]
    assert caught == []


def test_seed_failure_without_callback_is_visible(monkeypatch, tmp_path):
    _seed_fixture(monkeypatch, tmp_path)

    def raise_copy(*args, **kwargs):
        raise OSError("readonly filesystem")

    monkeypatch.setattr(paths.shutil, "copytree", raise_copy)
    with pytest.warns(RuntimeWarning, match="readonly filesystem"):
        paths.ensure_dirs()


def test_lifecycle_routes_directory_warnings_to_runtime_logger(monkeypatch):
    from necli.bootstrap import lifecycle

    handlers = []
    monkeypatch.setattr(lifecycle, "ensure_dirs", lambda *, on_warning: handlers.append(on_warning))
    lifecycle.ApplicationLifecycle.__new__(lifecycle.ApplicationLifecycle).initialize_data()
    assert handlers == [lifecycle.runtime_logger.logger.warning]

