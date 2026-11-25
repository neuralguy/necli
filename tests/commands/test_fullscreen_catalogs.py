import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.core.models.skills import SkillSummary
from necli.interfaces.cli.commands.menus import skills, tools
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui import menu, overlays
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width, strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.shared.localization import Localization
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def presentation(tmp_path):
    """Provide actual theme and localization dependencies without persisted user state"""
    general = SimpleNamespace(get=lambda *, key, default=None: default)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    return ui


def rendered_screen(*, overlay, ui, width):
    """Exercise the shared shell renderer and validate the entire visible frame"""
    owner = SimpleNamespace(overlay=overlay, ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 18)
    text = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
    lines = text.splitlines()
    assert len(lines) == 18
    assert all(cell_width(s=line) == cell_width(s=lines[0]) for line in lines)
    assert cell_width(s=lines[0]) <= width
    return text


@pytest.mark.parametrize("width", [24, 48, 100])
def test_card_catalog_search_and_scroll(presentation, width):
    """Keep catalog frames intact while filtering and scrolling through original items"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    items = [{"label": f"Tool {index:02}", "hint": "Description", "badge": "Enabled"} for index in range(30)]

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=items, shell=shell, ui=ui, title="Tools", catalog=True)
        overlay.shell = shell
        assert overlay.expand_height
        assert overlay.restore_input_to_bottom
        initial = rendered_screen(overlay=overlay, ui=ui, width=width)
        assert "Tool 00" in initial
        overlay.selected = 29
        assert "Tool 29" in rendered_screen(overlay=overlay, ui=ui, width=width)
        overlay.on_text_changed(text="Tool 17")
        assert overlay._original_index() == 17
        assert "Tool 17" in rendered_screen(overlay=overlay, ui=ui, width=width)
        overlay.on_text_changed(text="absent")
        assert ui.localization.t(key="common.no_data") in rendered_screen(overlay=overlay, ui=ui, width=width)
        nested = CardMenu(items=items[:1], shell=shell, ui=ui, title="Tool action")
        nested.shell = shell
        assert not nested.restore_input_to_bottom


@pytest.mark.parametrize("catalog", [False, True])
def test_card_rows_preserve_column_content_when_selected(presentation, monkeypatch, catalog):
    """Pass identical styled content to selected and unselected rows"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    item = {"label": "read", "hint": "session", "badge": "allow", "badge_style": "success", "cols": ["Enabled"]}
    captured = []
    original_row = menu.row

    def capture_row(**kwargs):
        """Record row content while exercising the actual renderer"""
        captured.append(kwargs)
        return original_row(**kwargs)

    monkeypatch.setattr(target=overlays, name="row", value=capture_row)

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=[item, dict(item)], shell=shell, ui=ui, catalog=catalog)
        overlay.render(width=120)

    rows = [entry for entry in captured if "read" in entry["label"]]
    assert len(rows) == 2
    assert rows[0]["selected"] is True
    assert rows[1]["selected"] is False
    assert rows[0]["label"] == rows[1]["label"]


def test_model_rows_preserve_column_content_when_selected(presentation, monkeypatch):
    """Keep the styled column payload unchanged across model row selection"""
    ui = presentation
    cells = [("model-id", menu.Palette(ui=ui).accent), ("  128K", menu.Palette(ui=ui).dim)]
    captured = []
    original_row = menu.row

    def capture_row(**kwargs):
        """Record content passed to the actual row renderer"""
        captured.append(kwargs["label"])
        return original_row(**kwargs)

    monkeypatch.setattr(target=menu, name="row", value=capture_row)
    menu.row_line(cells=cells, width=80, selected=False, ui=ui)
    menu.row_line(cells=cells, width=80, selected=True, ui=ui)
    assert captured == [menu.columns(cells=cells), menu.columns(cells=cells)]


def test_skills_catalog_render_and_creation(presentation, monkeypatch):
    """Render skill states and descriptions and navigate across the creation separator"""
    ui = presentation
    entries = [
        SkillSummary(name="alpha", description="First", path="/skills/alpha"),
        SkillSummary(name="beta", description="Second", path="/skills/beta"),
    ]
    service = SimpleNamespace(list=lambda: entries, is_active=lambda *, name: name == "alpha", user_directory=Path("/skills"))
    created = []
    calls = []
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))

    async def run_overlay(overlay):
        """Inspect the rendered catalog and choose creation once"""
        calls.append(overlay)
        overlay.shell = shell
        screen = rendered_screen(overlay=overlay, ui=ui, width=120)
        assert "First" in screen
        assert "Second" in screen
        assert ui.localization.t(key="skills.active") in screen
        assert ui.localization.t(key="skills.inactive") in screen
        assert ui.localization.t(key="skills.create") in screen
        assert overlay._is_skipped(idx=2)

        if len(calls) == 1:
            overlay.future = asyncio.get_running_loop().create_future()
            overlay.selected = 3
            overlay.handle_key(key="enter", event=None)
            return await overlay.future

        return None

    async def create(**kwargs):
        """Record the selected creation action"""
        created.append(kwargs)

    shell.run_overlay = run_overlay
    monkeypatch.setattr(skills, "_skill_create_interactive", create)

    with use_ui_settings(settings=ui.settings):
        asyncio.run(skills.skills_interactive(service=service, ui=ui, shell=shell))

    assert len(created) == 1
    assert len(calls) == 2


@pytest.mark.parametrize("width", [24, 48, 100])
def test_session_catalog_end_selects_last_session(presentation, monkeypatch, width):
    """Render the actual session selector through the shell and select its final row"""
    ui = presentation
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: width)
    sessions = [{"id": str(index), "title": f"Chat {index:02}", "working_dir": "/workspace"} for index in range(30)]

    async def run_overlay(*, overlay):
        """Inspect the full-height session frame before and after keyboard navigation"""
        assert overlay.restore_input_to_bottom
        initial = rendered_screen(overlay=overlay, ui=ui, width=width)
        assert "Chat 00" in initial

        assert cell_width(s=initial.splitlines()[0]) == width

        overlay.handle_key(key="end", event=None)
        assert "Chat 29" in rendered_screen(overlay=overlay, ui=ui, width=width)
        return overlay.selected

    shell = SimpleNamespace(run_overlay=run_overlay, overlay_budget=lambda: 18)

    with use_ui_settings(settings=ui.settings):
        assert asyncio.run(menu.select_session_menu(sessions=sessions, working_dir="/workspace", pinned=None, shell=shell, ui=ui)) == 29


def test_session_title_uses_available_width(presentation, monkeypatch):
    """Keep long session titles visible when the terminal has enough room"""
    ui = presentation
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: 150)
    title = "Long session " + "x" * 90
    sessions = [{"id": "long", "title": title, "working_dir": "/workspace"}]

    async def run_overlay(*, overlay):
        """Check the actual catalog rendering"""
        screen = rendered_screen(overlay=overlay, ui=ui, width=150)
        assert title in screen
        return None

    shell = SimpleNamespace(run_overlay=run_overlay, overlay_budget=lambda: 18)

    with use_ui_settings(settings=ui.settings):
        asyncio.run(menu.select_session_menu(sessions=sessions, working_dir="/workspace", pinned=None, shell=shell, ui=ui))


def test_tools_catalog_sizes_for_widest_columns(presentation):
    """Show full tool descriptions when the terminal has enough room"""
    ui = presentation
    entries = [
        {"name": "long_tool_name_for_testing", "description": "Short", "enabled": True},
        {"name": "other", "description": "A description that needs enough space to remain fully visible", "enabled": False},
    ]
    services = SimpleNamespace(tools=SimpleNamespace(list_tools=lambda: entries))
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))

    with use_ui_settings(settings=ui.settings):
        overlay = tools.ToolsMenu(services=services, shell=shell, ui=ui)
        screen = strip_ansi(s=overlay.render(width=150))
        assert entries[1]["description"] in screen
        assert cell_width(s=strip_ansi(s=overlay.render(width=48)).splitlines()[0]) <= 48


@pytest.mark.slow
@pytest.mark.integration
def test_catalogs_enter_and_leave_real_terminal_screen(tmp_path):
    """Open each requested catalog in a real terminal and cancel back to agent input"""
    rig = TerminalRig(tmp_path, lambda _: ("CATALOG_READY_REPLY", []))
    rig.start(timeout=30)

    try:
        rig.send("Create a saved conversation")
        rig.until(lambda: b"CATALOG_READY_REPLY" in rig.output, timeout=20)

        for command in ("/tools", "/sessions", "/permissions"):
            start = len(rig.output)
            rig.send(command)
            rig.until(lambda start=start: b"\x1b[?1049h" in rig.output[start:], timeout=15)
            os.write(rig.master, b"\x03")
            rig.until(lambda start=start: b"\x1b[?1049l" in rig.output[start:], timeout=15)

    finally:
        rig.close()
