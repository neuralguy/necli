from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.markers import is_slow, semantic_group

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_ORIGINAL_ENVIRONMENT = {
    name: os.environ.get(name)
    for name in (
        "NECLI_HOME",
        "NECLI_LOG_DIR",
        "LOGURU_AUTOINIT",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONPATH",
    )
}
_TEST_SANDBOX: Path | None = None


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Set collection-time environment and pytest's temporary root"""
    global _TEST_SANDBOX
    requested_basetemp = config.option.basetemp
    if requested_basetemp is None:
        sandbox_parent = _REPOSITORY_ROOT / ".data" / "refactor-tests"
    else:
        sandbox_parent = Path(requested_basetemp)

    sandbox_parent = sandbox_parent.resolve()

    if not sandbox_parent.is_relative_to(_REPOSITORY_ROOT):
        raise pytest.UsageError("--basetemp must be inside the repository")

    sandbox_parent.mkdir(parents=True, exist_ok=True)
    _TEST_SANDBOX = Path(tempfile.mkdtemp(prefix="pytest-", dir=sandbox_parent))
    os.environ["NECLI_HOME"] = str(_TEST_SANDBOX / "home")
    os.environ["NECLI_LOG_DIR"] = str(_TEST_SANDBOX / "logs")
    os.environ["LOGURU_AUTOINIT"] = "0"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    # `pythonpath = src` only affects the pytest process; child Python/CLI
    # processes must import this checkout too, not a stale installed package.
    inherited_path = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = str(_REPOSITORY_ROOT / "src") + (
        os.pathsep + inherited_path if inherited_path else ""
    )
    config.option.basetemp = str(_TEST_SANDBOX / "basetemp")

    for directory in (Path(os.environ["NECLI_HOME"]), Path(os.environ["NECLI_LOG_DIR"])):
        directory.mkdir(parents=True, exist_ok=True)


def pytest_unconfigure(config: pytest.Config) -> None:
    """Restore the original environment and remove this test process sandbox"""
    for name, value in _ORIGINAL_ENVIRONMENT.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    if _TEST_SANDBOX is not None:
        shutil.rmtree(_TEST_SANDBOX)


@pytest.fixture
def isolated_necli_home() -> Iterator[Path]:
    """Provide a per-test home directory inside the session sandbox"""
    path = Path(tempfile.mkdtemp(prefix="home-", dir=_TEST_SANDBOX))

    try:
        yield path
    finally:
        shutil.rmtree(path)


@pytest.fixture
def isolated_log_dir() -> Iterator[Path]:
    """Provide a per-test log directory inside the session sandbox"""
    path = Path(tempfile.mkdtemp(prefix="logs-", dir=_TEST_SANDBOX))

    try:
        yield path
    finally:
        shutil.rmtree(path)


@pytest.fixture
def bound_ui_settings(tmp_path):
    """Bind isolated production appearance settings for rendering tests"""
    from necli.infrastructure.configuration.ui import UiSettingsAdapter
    from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings

    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default),
        file=tmp_path / "ui.toml",
    )

    with use_ui_settings(settings=settings):
        yield settings


_TEST_GROUPS = ("unit", "architecture", "integration", "live")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Assign one behavioral group and an independent slow marker to each test.

    Explicit markers on tests or modules take precedence over path defaults.
    """
    for item in items:
        relative_path = Path(str(item.path)).resolve().relative_to(_REPOSITORY_ROOT / "tests")
        groups = [group for group in _TEST_GROUPS if item.get_closest_marker(group)]
        if len(groups) > 1:
            raise pytest.UsageError(f"Conflicting test groups on {item.nodeid}: {groups}")
        if not groups:
            item.add_marker(getattr(pytest.mark, semantic_group(relative_path)))

        # pytest's parametrized item.name includes [case], originalname does not.
        name = getattr(item, "originalname", None) or item.name.split("[", 1)[0]
        if not item.get_closest_marker("slow") and is_slow(relative_path, name):
            item.add_marker(pytest.mark.slow)
