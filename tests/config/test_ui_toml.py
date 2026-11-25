import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomlkit

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import settings as settings_menu
from necli.interfaces.cli.commands.menus import themes
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.working_view import WorkingRound
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization
from tests.ui.test_themes import MemorySettings


def test_legacy_settings_migrate_and_write_preserves_comments(tmp_path: Path) -> None:
    """Migrate legacy settings while preserving comments and custom values on writes"""
    legacy = tmp_path / "ui.json"
    legacy.write_text(data='{"limits":{"max_width":120},"diff_colors":{"bg_add":null},"subagent":{"max_concurrency":3}}', encoding="utf-8")
    general = MemorySettings()
    general.values.update({"theme": "necli", "theme_custom": {"accent": "#123456"}})
    adapter = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    assert adapter.get(key="limits.max_width") == 120
    assert adapter.get(key="colors.accent") == "#123456"
    assert adapter.get(key="subagent.max_concurrency") == 3
    assert legacy.exists()
    file = tmp_path / "ui.toml"
    file.write_text(data=file.read_text(encoding="utf-8") + "\n# Keep this explanation\n", encoding="utf-8")
    adapter.set_value(key="extend", value="builtin:themes/necli.toml")
    assert "# Keep this explanation" in file.read_text(encoding="utf-8")
    assert adapter.get(key="colors.accent") == "#123456"
    assert "symbols" not in tomlkit.parse(string=file.read_text(encoding="utf-8"))


def test_relative_parent_arrays_and_external_edits(tmp_path: Path) -> None:
    """Resolve relative parent themes, override arrays, and observe external edits"""
    directory = tmp_path / "themes"
    directory.mkdir()
    parent = directory / "custom.toml"
    parent.write_text(data='extend = "builtin:themes/necli.toml"\n[spinner]\nframes = ["a", "b"]\n', encoding="utf-8")
    file = tmp_path / "ui.toml"
    file.write_text(data='extend = "themes/custom.toml"\n[spinner]\nframes = ["x"]\n', encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file)
    assert adapter.get(key="spinner.frames") == ["x"]
    assert adapter.get(key="colors.success") == "#82ca8f"
    parent.write_text(data='extend = "builtin:themes/necli.toml"\n[colors]\nsuccess = "#a6e22e"\n', encoding="utf-8")
    assert adapter.get(key="colors.success") == "#82ca8f"
    adapter.refresh_appearance()
    assert adapter.get(key="colors.success") == "#a6e22e"


@pytest.mark.parametrize("content", [
    'extend = ["builtin:themes/necli.toml"]',
    'extend = "ui.toml"',
    'extend = "missing.toml"',
    'extend = "builtin:themes/necli.toml"\n[limits]\nmax_wdith = 12',
    'extend = "builtin:themes/necli.toml"\n[colors]\naccent = "not-a-color"',
    'extend = "builtin:themes/necli.toml"\n[spinner]\nframes = []',
    'extend = "builtin:themes/necli.toml"\n[terminal_styles]\nframe = "{missing}"',
    'extend = "builtin:themes/necli.toml"\n[borders]\nsubagent = "NOT_A_BOX"',
    'extend = "builtin:themes/necli.toml"\n[spinner]\nrich_name = "missing"',
    'extend = "builtin:themes/necli.toml"\n[animation]\nshimmer_radius = 0.0',
    'extend = "builtin:themes/necli.toml"\n[symbols]\nhorizontal = "wide"',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [1, 2, 3]',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [-1, 2]',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [true, false]',
    'extend = "builtin:themes/necli.toml"\n[styles]\nstrong = "not-a-style"',
    'extend = "builtin:themes/necli.toml"\n[markdown_styles]\nh2 = "bold {missing}"',
    'extend = "builtin:themes/necli.toml"\n[animation]\npreview_brightness = []',
])
def test_invalid_documents_are_not_overwritten(tmp_path: Path, content: str) -> None:
    """Reject invalid settings documents without overwriting their contents"""
    file = tmp_path / "ui.toml"
    file.write_text(data=content, encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file)

    with pytest.raises((ValueError, FileNotFoundError)):
        adapter.set_value(key="limits.max_width", value=90)

    assert file.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("theme", ["necli", "themes/re-zero"])
def test_theme_menu_persists_builtin_and_local_selection(tmp_path: Path, monkeypatch, theme: str) -> None:
    """Persist built-in and local theme selections alongside existing overrides"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    directory = tmp_path / "themes"
    directory.mkdir()
    (directory / "re-zero.toml").write_text(
        data='extend = "builtin:base.toml"\n[colors]\naccent = "#8bd5ff"\n', encoding="utf-8",
    )
    adapter.set_value(key="tools.shell.emoji", value=">")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())

    async def pick(**kwargs):
        """Select the requested theme from the menu items"""
        return next(index for index, item in enumerate(kwargs["items"]) if item["label"] == theme)

    monkeypatch.setattr(target=themes, name="card_menu", value=pick)
    asyncio.run(main=themes.themes_interactive(services=SimpleNamespace(settings=adapter), ui=ui, shell=SimpleNamespace()))
    if theme.startswith("themes/"):
        reference = f"{theme}.toml"
    else:
        reference = f"builtin:themes/{theme}.toml"

    assert adapter.get(key="extend") == reference
    restored = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    assert restored.get(key="extend") == reference
    assert restored.get(key="colors.accent") == adapter.get(key="colors.accent")
    assert restored.get(key="tools.shell.emoji") == ">"


def test_finishing_tool_call_after_settings_change_clears_active_calls(tmp_path: Path) -> None:
    """Clear active tool calls when settings change before a call finishes"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    with use_ui_settings(settings=adapter):
        projection = CliAgentProjection(render_store=RenderStore())
        projection.context = SimpleNamespace(
            silent_console=True, interrupt_level=0, hard_interrupted=False
        )
        working = WorkingRound(projection=projection, model="model", index=0)
        working.begin_call(name="shell", detail="first")
        adapter.set_value(key="symbols.separator", value=" <> ")
        working.finish_call(name="shell")
        assert working.active_calls == []


def test_ui_settings_menu_dispatches_theme_selection(tmp_path: Path, monkeypatch) -> None:
    """Dispatch theme selection from the UI settings menu with the same adapter"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())
    opened = []

    async def select_themes(**kwargs):
        """Select the themes entry once, then exit the settings menu"""
        if not opened:
            return next(
                index for index, item in enumerate(kwargs["items"])
                if item["label"] == ui.localization.t(key="themes.title")
            )
        return None

    async def open_themes(**kwargs):
        """Record the settings adapter passed to the themes menu"""
        opened.append(kwargs["services"].settings)

    monkeypatch.setattr(target=settings_menu, name="card_menu", value=select_themes)
    monkeypatch.setattr(target=settings_menu, name="themes_interactive", value=open_themes)
    asyncio.run(main=settings_menu.settings_interactive(
        action="ui", services=SimpleNamespace(settings=adapter), ui=ui, shell=SimpleNamespace(),
        user_prompts=None, notifications=None, open_insights=None,
    ))
    assert opened == [adapter]
