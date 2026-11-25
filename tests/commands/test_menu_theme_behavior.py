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


@pytest.mark.parametrize("width", [80, 120])
def test_space_cycles_variant_and_enter_applies_it(deps, fake_shell, monkeypatch, width):
    """Cycle a theme variant with space and persist the shown variant on enter"""
    async def navigate(overlay):
        """Toggle variants on the real overlay and confirm with the highlighted row"""
        overlay.shell = fake_shell

        with use_ui_settings(settings=deps.settings):
            overlay.render(width=width)
            dark_icon = overlay.items[0]["icon"]
            overlay.handle_key("space", None)
            assert overlay.items[0]["icon"] != dark_icon
            assert "светлая" in overlay.footer_fn(overlay._original_index())
            overlay.handle_key("space", None)
            assert overlay.items[0]["icon"] == dark_icon
            assert "тёмная" in overlay.footer_fn(overlay._original_index())
            overlay.handle_key("space", None)

        return 0

    monkeypatch.setattr(target=fake_shell, name="run_overlay", value=navigate)
    asyncio.run(main=themes.themes_interactive(
        services=SimpleNamespace(settings=deps.settings), ui=deps, shell=fake_shell,
    ))
    assert deps.settings.get(key="extend") == "builtin:themes/necli.toml"
    assert deps.settings.get(key="variant") == "light"
    assert deps.settings.get(key="colors.accent") == "#006a58"


def test_space_keeps_single_variant_theme_unchanged(deps, fake_shell, monkeypatch, tmp_path):
    """Leave flat themes on their only variant when space is pressed"""
    (tmp_path / "themes" / "paper.toml").write_text(
        data='extend = "builtin:base.toml"\n[colors]\nbg_output = "#f4f1e8"\n',
        encoding="utf-8",
    )

    async def navigate(overlay):
        """Press space on the flat theme and verify nothing cycles"""
        overlay.shell = fake_shell

        with use_ui_settings(settings=deps.settings):
            index = next(
                position for position, item in enumerate(overlay.items)
                if item["label"] == "themes/paper"
            )
            overlay.selected = index
            icon = overlay.items[index]["icon"]
            overlay.handle_key("space", None)
            assert overlay.items[index]["icon"] == icon

        return None

    monkeypatch.setattr(target=fake_shell, name="run_overlay", value=navigate)
    asyncio.run(main=themes.themes_interactive(
        services=SimpleNamespace(settings=deps.settings), ui=deps, shell=fake_shell,
    ))
    assert deps.settings.get(key="variant", default="dark") != "light"



