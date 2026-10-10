from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:
    import tomli as tomllib  # Python 3.10 test dependency

import ownership
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def test_packaging_metadata_points_at_canonical_cli_and_packages():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert metadata["project"]["scripts"]["necli"] == "necli.cli:cli"
    assert metadata["tool"]["setuptools"]["packages"]["find"]["include"] == ["necli*"]
    assert not any((SRC / name).exists() for name in ("main.py", "main_runtime.py", "_bundle"))
    assert (SRC / "necli" / "__main__.py").is_file()


def test_bundled_files_live_with_canonical_package():
    from necli.infrastructure.configuration.paths import resource_path

    bundle = SRC / "necli/resources/bundle"
    assert resource_path("_bundle") == bundle
    assert resource_path("_bundle", "agents", "implement", "AGENT.md").is_file()
    assert resource_path("_bundle", "skills", "default", "docx-mastery", "SKILL.md").is_file()
    assert resource_path("_bundle", "locales", "ru.py").is_file()
    report = SRC / "necli/interfaces/shared/insights"
    assert (report / "static/report.css").is_file()
    assert (report / "static/report.js").is_file()
    assert (report / "templates/report.html").is_file()


def test_legacy_entrypoint_and_locales_imports_are_not_left_behind():
    for base in (SRC, ROOT / "tests"):
        for path in base.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [node.module or ""]
                else:
                    continue
                assert all(
                    x not in {"main", "main_runtime", "_bundle"} and not x.startswith("_bundle.")
                    for x in modules
                ), path


def test_entrypoint_and_resource_boundaries_in_architecture():
    report = ownership.static_report()
    modules = ownership.source_modules()
    assert set(modules) == set(ownership.OWNERS)
    assert ownership.OWNERS["necli.cli"] == "ENTRYPOINT"
    assert ownership.OWNERS["necli.runtime"] == "ENTRYPOINT"
    assert ownership.OWNERS["necli.__main__"] == "ENTRYPOINT"
    assert ownership.OWNERS["necli.resources.bundle"] == "RESOURCE"
    assert ownership.OWNERS["necli.resources.bundle.locales"] == "INTERFACE_SHARED"
    assert not report["forbidden_edges"]
    assert not report["bypasses"]
    assert not report["cycles"]
    assert not report["unmapped_modules"]


def test_installed_layout_uses_user_writable_state_and_log_paths(tmp_path):
    script = """
from pathlib import Path
import os
from necli.infrastructure.persistence import settings_store
from necli.infrastructure.configuration import logger, paths
assert settings_store.resolve_base_dir() == Path.home() / ".necli"
assert logger._resolve_log_dir() == Path.home() / ".necli" / "logs"
assert paths.resource_path("_bundle", "locales", "en.py").is_file()
assert not (Path.home() / ".necli").exists()
"""
    # Override __file__ only in a separate process. The unpacked module still
    # behaves as an installed wheel if its source parent has no checkout marker.
    script = script.replace(
        'assert settings_store.resolve_base_dir() == Path.home() / ".necli"',
        'settings_store.__file__ = str(Path.home() / "lib" / "site-packages" / "necli" / "infrastructure" / "persistence" / "settings_store.py")\n'
        'logger.__file__ = str(Path.home() / "lib" / "site-packages" / "necli" / "infrastructure" / "configuration" / "logger.py")\n'
        'assert settings_store.resolve_base_dir() == Path.home() / ".necli"',
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            "PATH": str(Path(sys.executable).parent),
            "HOME": str(tmp_path),
            "PYTHONPATH": str(SRC),
            "LOGURU_AUTOINIT": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_package_declares_required_document_and_telegram_parsers():
    """Check mandatory frontend and document imports have declared dependencies"""
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = {
        Requirement(requirement_string=dependency).name
        for dependency in metadata["project"]["dependencies"]
    }
    assert {
        "aiogram",
        "chatgpt-md-converter",
        "openpyxl",
        "pymupdf",
        "pdfplumber",
        "pylatexenc",
    } <= dependencies


def test_python310_floor_matches_all_source_syntax():
    """Prevent raising the interpreter floor without a deliberate migration."""
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert metadata["project"]["requires-python"] == ">=3.10"
    for source in SRC.rglob("*.py"):
        ast.parse(source.read_text(encoding="utf-8"), filename=str(source), feature_version=(3, 10))
