import os
import time
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import Palette
from necli.interfaces.cli.ui.overlays import SettingsMenu, cell_width, strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def presentation(tmp_path):
    """Provide isolated theme and translation dependencies"""
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    return UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)


@pytest.mark.parametrize("width", [24, 48, 100])
@pytest.mark.parametrize("language", ["en", "ru"])
def test_compact_frame_through_shell_renderer(presentation, width, language):
    """Preserve the mentor frame, search mapping, scrolling and nested presentation"""
    ui = presentation
    ui.localization.set_lang(lang=language)
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 18)
    items = [{"label": f"Item {index:02}", "hint": "Description", "badge": "On"} for index in range(30)]

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=items, shell=shell, ui=ui, title="Settings", framed=True)
        overlay.shell = shell
        owner.overlay = overlay
        mentor = SettingsMenu(items=[{"label": "Review", "value": "On"}], title="Mentor", subtitle="", ui=ui)
        mentor_frame = strip_ansi(s=mentor.render(width=width)).splitlines()
        initial = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        lines = initial.splitlines()
        assert lines[0].startswith("╭")
        assert lines[-1].endswith("╯")
        assert mentor_frame[0].startswith("╭")
        assert len(lines) <= 18
        assert all(cell_width(s=line) == cell_width(s=lines[0]) for line in lines)
        assert cell_width(s=lines[0]) <= width
        assert "Item 00" in initial
        assert "Description" not in initial
        assert not overlay.restore_input_to_bottom

        for _ in range(29):
            overlay.handle_key(key="down", event=None)

        assert "Item 29" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        overlay.on_text_changed(text="Description")
        assert len(overlay.items) == 30
        overlay.on_text_changed(text="Item 17")
        assert overlay._original_index() == 17
        assert "Item 17" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        overlay.on_text_changed(text="missing")
        assert ui.localization.t(key="common.no_data") in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        nested = CardMenu(items=items[:1], shell=shell, ui=ui, title="Nested editor")
        assert not nested.render(width=width).startswith("╭")


@pytest.mark.parametrize("width", [24, 48, 100, 160])
def test_plugin_detail_facts_use_catalog_description_style(presentation, width):
    """Render detail descriptions with the same style as catalog hints"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 40)
    overlay = CardMenu(items=[{'label': 'Install'}], shell=shell, ui=ui, title='Plugin', facts=['Description'], facts_style='secondary', framed=True)
    rendered = overlay.render(width=width)
    palette = Palette(ui=ui)
    assert f'{palette.dim}Description' in rendered


@pytest.mark.parametrize("width", [24, 48, 100, 160])
def test_names_and_values_wrap_without_losing_text(presentation, width):
    """Keep long names and values through the actual shell frame"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 40, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    name = "Appearance 界面 " + "x" * 50
    value = "Persistent settings 界面 " + "y" * 50
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 40)

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=[{"label": name, "badge": value, "hint": "Hidden explanation"}], shell=shell, ui=ui, title="Settings", framed=True)
        overlay.shell = shell
        owner.overlay = overlay
        lines = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner)).splitlines()
        marker = ui.settings.get(key="symbols.prompt")
        content = "".join(line.strip("│ ").removeprefix(marker).lstrip() for line in lines[1:-1])
        assert "".join(name.split()) in "".join(content.split())
        assert "".join(value.split()) in "".join(content.split())
        assert "Hidden explanation" not in content
        assert all(cell_width(s=line) <= width for line in lines)
        assert "…" not in content

        if width == 160:
            assert cell_width(s=lines[0]) > 72


@pytest.mark.parametrize("width", [24, 48, 100, 160])
def test_compact_rows_match_mentor_without_description_rows(presentation, width):
    """Match mentor rendering without letting hidden hints widen the panel"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 40, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    items = [
        {"label": "Automatic review", "badge": "On", "hint": "Explanation " * 40},
        {"label": "Review rounds", "badge": "3", "hint": "Another explanation"},
    ]
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 40)

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=items, shell=shell, ui=ui, title="Mentor", framed=True)
        overlay.shell = shell
        owner.overlay = overlay
        mentor = SettingsMenu(items=items, title="Mentor", subtitle="", ui=ui)
        rendered = ShellLayoutMixin._overlay_ansi(owner)
        assert rendered == mentor.render(width=width)
        assert "Explanation" not in strip_ansi(s=rendered)


def test_compact_multiselect_keeps_selection_after_filtering(presentation):
    """Show and update checked models using their original indices"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 20, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    overlay = CardMenu(items=[{"label": "First"}, {"label": "Second"}], shell=shell, ui=ui, title="Models", framed=True, multi=True, split_focus=True, checked={0})

    with use_ui_settings(settings=ui.settings):
        overlay.on_text_changed(text="Second")
        assert ui.settings.get(key="menu_icons.disabled") in strip_ansi(s=overlay.render(width=80))
        overlay.handle_key(key="space", event=None)
        assert overlay.checked == {0, 1}
        assert ui.settings.get(key="menu_icons.enabled") in strip_ansi(s=overlay.render(width=80))
        assert overlay._original_index() == 1


@pytest.mark.integration
@pytest.mark.slow
def test_requested_menus_open_and_cancel_in_real_terminal(tmp_path):
    """Open every requested command and return to input without invoking actions"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("COMPACT_MENUS_READY", []))

    try:
        rig.start(timeout=30)

        for command in ("/tg", "/insights", "/prompts", "/helpers", "/lsp", "/mcp", "/lang", "/ui", "/agents", "/plugin", "/skills", "/autoprune"):
            start = len(rig.output)
            rig.send(text=command)
            rig.until(predicate=lambda start=start: "╭".encode() in rig.output[start:], timeout=15)
            rig.until(predicate=lambda start=start: "╰".encode() in rig.output[start:], timeout=15)
            os.write(rig.master, b"\x03")
            time.sleep(0.4)

        rig.send(text="Confirm input still works")
        rig.until(predicate=lambda: b"COMPACT_MENUS_READY" in rig.output, timeout=20)

    finally:
        rig.close()
