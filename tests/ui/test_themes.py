from pathlib import Path

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.themes import (
    ansi_24bit,
    get_active_theme_name,
    get_active_variant,
    list_themes,
    set_theme,
    t,
)
from necli.interfaces.cli.ui.overlays import role_fg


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
    discovered = settings.get(key="ui.themes")
    assert discovered["necli"]["variants"] == ["dark", "light"]
    assert discovered["themes/custom"]["variants"] == ["dark", "light"]
    settings.set_value(key="colors.warning", value="#abcdef")
    revision = settings.appearance_revision()
    set_theme(name="themes/custom", variant="dark", settings=settings)
    assert settings.get(key="extend") == "themes/custom.toml"
    assert get_active_theme_name(settings=settings) == "themes/custom"
    assert t(role="accent", settings=settings) == "#8bd5ff"
    assert t(role="warning", settings=settings) == "#abcdef"
    assert settings.appearance_revision() != revision
    file.write_text(
        data='extend = "builtin:themes/necli.toml"\n[colors]\naccent = "#b49aee"\n',
        encoding="utf-8",
    )
    assert t(role="accent", settings=settings) == "#8bd5ff"
    settings.refresh_appearance()
    assert t(role="accent", settings=settings) == "#b49aee"
    set_theme(name="necli", variant="dark", settings=settings)
    file.unlink()
    assert "themes/custom" not in list_themes(settings=settings)
    assert get_active_theme_name(settings=settings) == "necli"


def test_variant_selection_switches_resolved_palette(settings) -> None:
    """Apply the light variant of a theme without touching personal overrides"""
    set_theme(name="necli", variant="dark", settings=settings)
    assert get_active_variant(settings=settings) == "dark"
    assert t(role="accent", settings=settings) == "#6ddebd"
    assert t(role="bg_output", settings=settings) == "#081520"
    settings.set_value(key="colors.warning", value="#abcdef")
    set_theme(name="necli", variant="light", settings=settings)
    assert get_active_variant(settings=settings) == "light"
    assert t(role="accent", settings=settings) == "#006a58"
    assert t(role="bg_output", settings=settings) == "#edf3f9"
    assert t(role="warning", settings=settings) == "#abcdef"


def test_flat_theme_reports_single_detected_variant(settings, tmp_path: Path) -> None:
    """Offer one auto-detected variant for a flat theme without variant sections"""
    directory = tmp_path / "themes"
    directory.mkdir()
    (directory / "paper.toml").write_text(
        data='extend = "builtin:base.toml"\n[colors]\nbg_output = "#f4f1e8"\n',
        encoding="utf-8",
    )
    discovered = settings.get(key="ui.themes")
    assert discovered["themes/paper"]["variants"] == ["light"]
    assert discovered["themes/paper"]["light"]["colors"]["bg_output"] == "#f4f1e8"


def test_unknown_variant_value_is_rejected(settings) -> None:
    """Reject variant values outside the supported polarity names"""
    with pytest.raises(ValueError):
        settings.set_value(key="variant", value="blue")


def test_dim_role_uses_dim_text_color(settings) -> None:
    """Use the configured subdued text color for legacy dim styling"""
    assert role_fg(role="dim", settings=settings) == role_fg(role="dim_text", settings=settings)


def test_unknown_role_is_not_silently_substituted(settings) -> None:
    """Make renderer mistakes visible rather than inventing a color"""
    with pytest.raises(KeyError):
        t(role="missing", settings=settings)


def test_rgb_color_is_encoded_as_24bit_ansi_foreground() -> None:
    """Convert configured RGB colors without fixed fallback colors"""
    assert ansi_24bit(color="#4a9eff") == "38;2;74;158;255"
