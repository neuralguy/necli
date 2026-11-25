from pathlib import Path

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.settings import UIConfig
from tests.ui.test_themes import MemorySettings


def test_ui_config_uses_resolved_defaults_and_tool_categories(tmp_path: Path) -> None:
    """Read all tool defaults from the owning TOML adapter"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    config = UIConfig(settings=settings)
    assert config.get(path="mascot.enabled") is True
    config.set(path="tools.shell.label", value="Terminal")
    config.set(path="tools.shell.emoji", value="T")
    config.set(path="tool_categories.network.color_role", value="warning")
    assert config.tool(name="shell")["label"] == "Terminal"
    assert config.tool(name="shell")["emoji"] == "T"
    assert config.tool(name="custom", category="network")["color_role"] == "warning"
    assert config.mcp_display(server="github", tool="search")["label"] == "github.search"
