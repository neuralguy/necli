from pathlib import Path

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview
from necli.interfaces.cli.ui.configuration.themes import (
    ansi_24bit,
    get_active_theme_name,
    list_themes,
    set_theme,
    t,
)
from necli.interfaces.cli.ui.overlays import role_fg, strip_ansi


class MemorySettings:
    """Keep general settings isolated from the runtime home"""

    def __init__(self) -> None:
        """Create an empty general settings store"""
        self.values = {}

    def get(self, *, key: str, default: object = None) -> object:
        """Read one configured value"""
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        """Store one configured value"""
        self.values[key] = value


@pytest.fixture
def settings(tmp_path: Path) -> UiSettingsAdapter:
    """Provide the real inherited appearance adapter"""
    return UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")


def test_user_themes_are_discovered_selected_and_refreshed(settings, tmp_path: Path) -> None:
    """Discover files on demand and apply user palettes without replacing the owner"""
    assert "themes/custom" not in list_themes(settings=settings)
    directory = tmp_path / "themes"
    directory.mkdir()
    file = directory / "custom.toml"
    file.write_text(
        data='extend = "builtin:themes/necli.toml"\n[colors]\naccent = "#8bd5ff"\n',
        encoding="utf-8",
    )
    assert "necli" in list_themes(settings=settings)
    assert "themes/custom" in list_themes(settings=settings)
    settings.set_value(key="colors.warning", value="#abcdef")
    revision = settings.appearance_revision()
    set_theme(name="themes/custom", settings=settings)
    assert settings.get(key="extend") == "themes/custom.toml"
    assert get_active_theme_name(settings=settings) == "themes/custom"
    assert t(role="accent", settings=settings) == "#8bd5ff"
    assert t(role="warning", settings=settings) == "#abcdef"
    assert settings.appearance_revision() != revision
    file.write_text(
        data='extend = "builtin:themes/necli.toml"\n[colors]\naccent = "#b49aee"\n',
        encoding="utf-8",
    )
    assert t(role="accent", settings=settings) == "#b49aee"
    set_theme(name="necli", settings=settings)
    file.unlink()
    assert "themes/custom" not in list_themes(settings=settings)
    assert get_active_theme_name(settings=settings) == "necli"


def test_dim_role_uses_dim_text_color(settings) -> None:
    """Use the configured subdued text color for legacy dim styling"""
    assert role_fg(role="dim", settings=settings) == role_fg(role="dim_text", settings=settings)


def test_unknown_role_is_not_silently_substituted(settings) -> None:
    """Make renderer mistakes visible rather than inventing a color"""
    with pytest.raises(KeyError):
        t(role="missing", settings=settings)


@pytest.mark.parametrize("width", [58, 73, 108])
def test_preview_sample_output_and_order(settings, width) -> None:
    """Show the requested output rows and native summary gutters in the theme grid"""
    configuration = settings.get(key="ui.themes")["necli"]
    output = strip_ansi(s=render_theme_preview(
        colors=configuration["colors"], configuration=configuration, width=width,
    ))

    for sample in (
        "test.py:1:", "test.py:2:", "test.py:3:",
        "def greet():", 'return "hello"', "greet()",
        "app.py", "config.toml", "README.md", "tests/",
        "Inspect the input", "Find the handler", "Check return values",
        "Update the code", "Run focused tests", "main", "sub",
    ):
        assert sample in output

    assert "Thinking" not in output
    assert output.index("Inspect the input") < output.index("Working")
    assert configuration["symbols"]["summary_branch"] in output
    assert configuration["symbols"]["summary_last"] in output


def test_ansi_24bit() -> None:
    """Convert configured RGB colors without fixed fallback colors"""
    assert ansi_24bit(color="#4a9eff") == "38;2;74;158;255"
