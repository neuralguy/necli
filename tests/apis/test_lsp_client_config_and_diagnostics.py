from __future__ import annotations

from pathlib import Path

import pytest

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools import lsp_client as lsp


def _fresh_manager() -> lsp.LSPManager:
    """Create an independent manager: LSP ownership is per runtime, not global."""
    return lsp.LSPManager()


def test_lang_id_maps_file_extensions() -> None:
    """Asserts file extensions map to language identifiers"""
    assert lsp._lang_id_for_path(Path("a.py")) == "python"
    assert lsp._lang_id_for_path(Path("a.tsx")) == "typescriptreact"
    assert lsp._lang_id_for_path(Path("a.rs")) == "rust"
    assert lsp._lang_id_for_path(Path("a.unknown")) == "plaintext"


def test_detect_root_prefers_marker_directory_over_file_parent(tmp_path) -> None:
    """Asserts a root marker directory wins over the plain parent"""
    root = tmp_path / "proj"
    nested = root / "pkg"
    nested.mkdir(parents=True)
    (root / "pyproject.toml").write_text("", encoding="utf-8")

    assert lsp._detect_root(nested / "m.py", ["pyproject.toml"]) == root


def test_detect_root_defaults_to_file_parent_without_marker(tmp_path) -> None:
    """Asserts a missing marker falls back to the file parent"""
    nested = tmp_path / "pkg"
    nested.mkdir()

    assert lsp._detect_root(nested / "m.py", ["missing.marker"]) == nested


def test_format_diagnostics_renders_severity_position_and_source() -> None:
    """Asserts each diagnostic renders severity, 1-based position and source tag"""
    formatted = lsp._format_diagnostics(
        [
            {
                "severity": 1,
                "range": {"start": {"line": 4, "character": 0}},
                "message": "boom",
                "source": "pyflakes",
                "code": "F1",
            }
        ],
        path=Path("/tmp/a.py"),
    )

    assert formatted.startswith("/tmp/a.py")
    assert "ERROR 5:0" in formatted
    assert "[pyflakes:F1]" in formatted
    assert "boom" in formatted


def test_format_diagnostics_reports_clean_file_when_no_findings() -> None:
    """Asserts an empty diagnostics list yields a summary without severity lines"""
    formatted = lsp._format_diagnostics([], path=Path("/tmp/a.py"))

    assert formatted
    assert "ERROR" not in formatted
    assert "WARN" not in formatted


def test_init_from_configs_keeps_only_enabled_available_servers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asserts disabled and missing commands are dropped"""
    manager = _fresh_manager()
    monkeypatch.setattr(lsp.shutil, "which", lambda cmd: "/usr/bin/true" if cmd == "true" else None)

    manager.init_from_configs(
        [
            {"id": "ok", "command": "true", "extensions": [".py"], "enabled": True},
            {"id": "off", "command": "true", "extensions": [".py"], "enabled": False},
            {"id": "missing", "command": "ghost-lsp", "extensions": [".py"]},
        ]
    )

    assert [cfg["id"] for cfg in manager._configs] == ["ok"]


def test_find_config_for_resolves_by_extension_and_none_when_unmatched() -> None:
    """Asserts configs resolve by file extension"""
    manager = _fresh_manager()

    manager._configs = [
        {"id": "py", "extensions": [".py", ".pyi"]},
        {"id": "go", "extensions": [".go"]},
    ]

    assert manager._find_config_for(Path("a.py"))["id"] == "py"
    assert manager._find_config_for(Path("a.go"))["id"] == "go"
    assert manager._find_config_for(Path("a.txt")) is None


def test_unavailable_reason_names_extension_and_read_fallback(tmp_path) -> None:
    """Asserts a missing config names the file extension and points to the read fallback"""
    manager = _fresh_manager()

    manager._configs = []
    reason = manager._unavailable_reason(tmp_path / "a.py")

    assert ".py" in reason
    assert "read" in reason.lower()


def test_exec_action_rejects_missing_path() -> None:
    """Asserts a missing path returns an error result"""
    result = lsp._exec_action(
        call=ToolCall(command="diagnostics", args={}),
        action="diagnostics",
        manager=_fresh_manager(),
    )

    assert result.status == "error"
    assert result.exit_code == 1


def test_exec_action_rejects_non_integer_position() -> None:
    """Asserts non-numeric positions return an error result"""
    result = lsp._exec_action(
        call=ToolCall(command="diagnostics", args={"path": "a.py", "line": "x", "character": 0}),
        action="diagnostics",
        manager=_fresh_manager(),
    )

    assert result.status == "error"
    assert result.exit_code == 1
