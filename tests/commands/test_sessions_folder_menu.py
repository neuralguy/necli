import asyncio
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.localization import Localization


@pytest.mark.parametrize("has_local", [True, False])
@pytest.mark.parametrize("toggle_key", ["c-a", "ctrl-a"])
def test_sessions_folder_filter_through_panel(tmp_path, has_local, toggle_key):
    """Exercise folder scope, search, pins, and selection through the panel overlay"""
    work = tmp_path / "work"
    other = tmp_path / "other" / "work"
    saved = [
        {"id": "outside", "title": "Outside", "working_dir": str(other)},
        {"id": "local", "title": "Local", "working_dir": str(work / "."), "messages": 17},
        {"id": "local-pin", "title": "Pinned local", "working_dir": str(work)},
    ]

    if not has_local:
        saved = saved[:1]

    pins = {"outside", "local-pin"}

    def get_pinned():
        """Return the isolated pinned-session state"""
        return set(pins)

    def toggle(*, sid):
        """Toggle one pinned session in the isolated store"""
        pins.symmetric_difference_update({sid})

    def get_setting(*, key, default=None):
        """Provide deterministic UI settings"""
        return default

    settings = UiSettingsAdapter(general=SimpleNamespace(get=get_setting), file=tmp_path / "ui.toml")
    ui = UiDependencies(
        settings=settings,
        localization=Localization(settings=settings),
        display=SimpleNamespace(),
    )

    async def run_overlay(*, overlay):
        """Run the real panel handler with deterministic keyboard events"""
        overlay.future = asyncio.get_running_loop().create_future()
        initial = overlay.render(width=100)
        assert "Outside" not in initial
        assert "17 msg" not in initial
        assert "show/hide other projects" in overlay.hint()

        if has_local:
            assert "search session" in initial
            assert "Time" in initial
            assert "Tokens" in initial
            assert "Project" not in initial
            assert overlay.total == 2
            assert "work" not in initial
            assert initial.index("Pinned local") < initial.index("Local")
            assert overlay.selected == 1
        else:
            assert overlay.total == 0

        overlay.handle_key(key=toggle_key, event=None)
        expanded = overlay.render(width=100)
        assert "Outside" in expanded
        assert "Project" in expanded
        assert "work" in expanded
        assert overlay.total == len(saved)

        if has_local:
            assert expanded.index("Outside") < expanded.index("Local")
            overlay.handle_key(key="down", event=None)
            overlay.handle_key(key="c-p", event=None)
            assert "local-pin" not in pins

        for key in "Outside":
            overlay.handle_key(key=key, event=None)

        assert overlay.total == 1
        overlay.handle_key(key=toggle_key, event=None)
        assert overlay.total == 0
        assert ui.localization.t(key="common.no_data") in overlay.render(width=100)
        overlay.handle_key(key=toggle_key, event=None)
        assert overlay.total == 1
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell = SimpleNamespace(app=None, ui=ui, run_overlay=run_overlay, overlay_budget=lambda: 22)
    with use_ui_settings(settings=settings):
        result = asyncio.run(
            select_session_menu(
                sessions=saved,
                current_id="local",
                working_dir=str(work),
                shell=shell,
                ui=ui,
                pinned=SimpleNamespace(get_pinned=get_pinned, toggle=toggle),
            )
        )
    assert result == 0
