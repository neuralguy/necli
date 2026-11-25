import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import bg
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.localization import Localization


def test_date_groups_and_confirmation_cancel(tmp_path):
    """Render local date sections and retain the session on cancelled deletion"""
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda **kw: kw.get("default")), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    today = datetime(2026, 10, 28, 12)
    saved = [
        {"id": str(days), "title": f"Item {days}", "working_dir": str(tmp_path), "updated_at": (today - timedelta(days=days)).timestamp()}
        for days in (0, 1, 2, 8)
    ]
    called = []
    service = SimpleNamespace(delete=lambda **kw: called.append(kw))
    async def run_overlay(*, overlay):
        """Inspect section headings and cancel a deletion"""
        overlay.future = asyncio.get_running_loop().create_future()
        rendered = overlay.render(width=100)

        for label in ("Today", "Yesterday", "This week", "Earlier"):
            assert label in rendered

        overlay.handle_key(key="c-d", event=None)
        pending = overlay.render(width=100)
        assert "Delete?" in pending
        assert bg(hex_color="#5c2020") in pending
        overlay.handle_key(key="down", event=None)
        assert "Delete?" not in overlay.render(width=100)
        overlay.handle_key(key="up", event=None)
        overlay.handle_key(key="c-d", event=None)
        assert "Delete?" in overlay.render(width=100)
        overlay.handle_key(key="down", event=None)
        overlay.handle_key(key="up", event=None)
        assert "Delete?" not in overlay.render(width=100)
        overlay.handle_key(key="enter", event=None)

        return await overlay.future

    class Clock(datetime):
        """Freeze local date grouping"""

        @classmethod
        def now(cls, tz=None):
            """Return the fixed local date"""
            return today

    shell = SimpleNamespace(app=None, ui=ui, run_overlay=run_overlay, overlay_budget=lambda: 22)

    with use_ui_settings(settings=settings), patch("necli.interfaces.cli.ui.menu.datetime", Clock):
        result = asyncio.run(select_session_menu(sessions=saved, working_dir=str(tmp_path), pinned=None, shell=shell, ui=ui, service=service))

    assert result == 0
    assert called == []
