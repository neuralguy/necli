import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.core.models.skills import SkillSummary
from necli.interfaces.cli.commands.menus import api, skills, tools
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui import menu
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
    assert lines[0].startswith("╭")
    assert lines[-1].endswith("╯")
    assert all(cell_width(s=line) == cell_width(s=lines[0]) for line in lines)
    assert cell_width(s=lines[0]) <= width
    return text


@pytest.mark.parametrize("width", [24, 48, 100])
def test_card_catalog_screen_search_scroll_and_nested_style(presentation, width):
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
        assert initial.splitlines()[2].strip("│ ") == ""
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
        assert not nested.render(width=width).startswith("╭")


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
        lines = screen.splitlines()
        beta = next(index for index, line in enumerate(lines) if "Second" in line)
        assert lines[beta + 1].strip("│ ") == ""
        assert ui.localization.t(key="skills.create") in lines[beta + 2]
        assert lines[beta + 2].index("+") == lines[beta].index(ui.settings.get(key="menu_icons.disabled"))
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
def test_session_catalog_shared_screen(presentation, monkeypatch, width):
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


def test_permission_catalog_extra_width(presentation):
    """Add horizontal room only to the permission catalog and respect terminal width"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    items = [{"label": "read", "badge": "ask"}]

    with use_ui_settings(settings=ui.settings):
        standard = CardMenu(items=items, shell=shell, ui=ui, title="Permissions", catalog=True)
        wider = CardMenu(items=items, shell=shell, ui=ui, title="Permissions", catalog=True, catalog_padding=8)
        standard.shell = shell
        wider.shell = shell
        standard_width = cell_width(s=strip_ansi(s=standard.render(width=100)).splitlines()[0])
        wider_width = cell_width(s=strip_ansi(s=wider.render(width=100)).splitlines()[0])
        assert wider_width == standard_width + 8
        assert cell_width(s=strip_ansi(s=wider.render(width=24)).splitlines()[0]) == 24


@pytest.mark.slow
@pytest.mark.integration
def test_catalogs_enter_and_leave_real_terminal_screen(tmp_path):
    """Open each requested catalog in a real terminal and cancel back to agent input"""
    rig = TerminalRig(tmp_path, lambda _: ("CATALOG_READY_REPLY", []))
    rig.start(timeout=30)

    try:
        rig.send("Create a saved conversation")
        rig.until(lambda: b"CATALOG_READY_REPLY" in rig.output, timeout=20)

        for command in ("/tools", "/sessions", "/permissions", "/api"):
            start = len(rig.output)
            rig.send(command)
            rig.until(lambda start=start: b"\x1b[?1049h" in rig.output[start:], timeout=15)
            rig.until(lambda start=start: "╭".encode() in rig.output[start:], timeout=15)
            os.write(rig.master, b"\x03")
            rig.until(lambda start=start: b"\x1b[?1049l" in rig.output[start:], timeout=15)

    finally:
        rig.close()


@pytest.mark.parametrize("width", [24, 48, 100])
def test_provider_catalog_actions_and_search(presentation, monkeypatch, width):
    """Preserve OAuth and add-provider actions through the actual full-screen selector"""
    ui = presentation
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: width)
    monkeypatch.setattr(api, "render_width", lambda **kwargs: width)
    services = SimpleNamespace(providers=SimpleNamespace(usage=lambda **kwargs: SimpleNamespace(values={})))

    async def run_overlay(*, overlay):
        """Check provider filtering and the final add-provider action"""
        assert overlay.restore_input_to_bottom
        text = rendered_screen(overlay=overlay, ui=ui, width=width)
        assert text.splitlines()[2].strip("│ ") == ""

        if width == 100:
            assert cell_width(s=text.splitlines()[0]) < 100

        overlay.handle_key(key="x", event=None)
        assert overlay.total == 2
        overlay.handle_key(key="escape", event=None)
        overlay.handle_key(key="end", event=None)
        rendered_screen(overlay=overlay, ui=ui, width=width)
        return overlay.selected

    shell = SimpleNamespace(run_overlay=run_overlay, overlay_budget=lambda: 18)

    with use_ui_settings(settings=ui.settings):
        assert asyncio.run(api._provider_menu(providers=[], active_api="", services=services, shell=shell, ui=ui)) == 0
