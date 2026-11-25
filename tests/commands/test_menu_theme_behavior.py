from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import themes
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, initial=None):
        self.values = dict(initial or {})

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


@pytest.fixture
def deps(tmp_path):
    directory = tmp_path / "themes"
    directory.mkdir()
    (directory / "custom.toml").write_text(
        data='extend = "builtin:themes/necli.toml"\n[colors]\nbg_output = "#123456"\n',
        encoding="utf-8",
    )
    settings = UiSettingsAdapter(general=Settings({"language": "ru"}), file=tmp_path / "ui.toml")
    return UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )


@pytest.fixture
def fake_shell(deps):
    return SimpleNamespace(
        app=None,
        ui=deps,
        overlay_budget=lambda: 22,
        run_overlay=lambda **kwargs: None,
        overlay_buffer=SimpleNamespace(text="", cursor_position=0),
    )


@pytest.mark.parametrize("width", [40, 80, 100, 140])
def test_theme_filtering_and_cancel_do_not_save_selection(deps, fake_shell, monkeypatch, width):
    """Render the actual theme overlay without saving while navigating or cancelling"""
    before = deps.settings.get(key="ui.resolved")

    async def navigate(overlay):
        """Exercise selection and filtering on the real overlay"""
        overlay.shell = fake_shell
        with use_ui_settings(settings=deps.settings):
            overlay.render(width=width)
            overlay.selected = (overlay.selected + 1) % len(overlay.items)
            second = overlay.render(width=width)
            assert deps.settings.get(key="ui.resolved") == before
            assert len(second.splitlines()) <= fake_shell.overlay_budget()
            assert all(cell_width(s=line) <= width for line in second.splitlines())
            overlay.on_text_changed(text="custom")
            filtered = overlay.render(width=width)
            assert "custom" in filtered
            overlay.on_text_changed(text="no-such-theme")
            overlay.render(width=width)
            assert overlay.background_color() is None

        return None

    monkeypatch.setattr(target=fake_shell, name="run_overlay", value=navigate)
    asyncio.run(main=themes.themes_interactive(
        services=SimpleNamespace(settings=deps.settings), ui=deps, shell=fake_shell,
    ))
    assert deps.settings.get(key="ui.resolved") == before



