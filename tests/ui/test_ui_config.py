from pathlib import Path

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.settings import UIConfig
from tests.ui.test_themes import MemorySettings


def test_ui_config_resolves_and_updates_mascot_setting(tmp_path: Path) -> None:
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    config = UIConfig(settings=settings)
    assert config.get(path="mascot.enabled") is True
    config.set(path="mascot.enabled", value=False)
    assert config.get(path="mascot.enabled") is False
