import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.localization import Localization


def test_sessions_catalog_actions_and_search(tmp_path, monkeypatch):
    """Exercise grouped browsing, title search, renaming, and confirmed deletion"""
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda **kw: kw.get("default")), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    now = datetime.now()
    saved = [
        {"id": "pin", "title": "Pinned", "working_dir": str(tmp_path), "updated_at": now.timestamp(), "search_content": "hidden needle", "cumulative_tokens": 12345},
        {"id": "old", "title": "Old", "working_dir": str(tmp_path), "updated_at": (now - timedelta(days=10)).timestamp()},
    ]
    pin_store = {"pin"}
    pinned = SimpleNamespace(get_pinned=lambda: set(pin_store), toggle=lambda sid: pin_store.symmetric_difference_update({sid}))
    stored = SimpleNamespace(title="Pinned")
    service = SimpleNamespace(load=Mock(return_value=stored), save=Mock(), delete=Mock())
    count = 0

    async def ask_text(**kwargs):
        """Provide a replacement title"""
        return "Renamed"

    async def run_overlay(*, overlay):
        """Drive the panel through search and session actions"""
        nonlocal count
        count += 1
        overlay.future = asyncio.get_running_loop().create_future()
        rendered = overlay.render(width=100)

        if count == 1:
            assert "Pinned" in rendered
            assert "Earlier" in rendered
            assert "12K" in rendered
            assert "Sessions · 1/2" in rendered.splitlines()[0]
            assert "1/2" not in rendered.splitlines()[-1]
            assert "★" not in rendered

            for key in "hddn_ndl":
                overlay.handle_key(key=key, event=None)

            assert overlay.total == 0
            assert "Sessions · 0/0" in overlay.render(width=100).splitlines()[0]
            overlay.handle_key(key="escape", event=None)

            for key in "pnnd":
                overlay.handle_key(key=key, event=None)

            assert overlay.total == 1
            overlay.handle_key(key="escape", event=None)
            overlay.handle_key(key="c-r", event=None)
        elif count == 2:
            assert "Renamed" in rendered
            overlay.handle_key(key="c-d", event=None)
            assert "Delete?" in overlay.render(width=100)
            service.delete.assert_not_called()
            overlay.handle_key(key="c-d", event=None)
            assert not overlay.future.done()
            assert overlay.total == 1
            assert "Renamed" not in overlay.render(width=100)
            assert "Old" in overlay.render(width=100)
            overlay.handle_key(key="enter", event=None)
        else:
            raise AssertionError("Deletion reopened the catalog")

        return await overlay.future

    monkeypatch.setattr("necli.interfaces.cli.ui.menu.ask_text", ask_text)
    shell = SimpleNamespace(app=None, ui=ui, run_overlay=run_overlay, overlay_budget=lambda: 22)

    with use_ui_settings(settings=settings):
        result = asyncio.run(select_session_menu(sessions=saved, working_dir=str(tmp_path), pinned=pinned, shell=shell, ui=ui, service=service))

    assert result == 1
    assert stored.title == "Renamed"
    service.save.assert_called_once_with(session=stored)
    service.delete.assert_called_once_with(session_id="pin")
    assert not pin_store
