import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.slash_handler import handle_slash_result
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.localization import Localization
from necli.infrastructure.configuration.ui import UiSettingsAdapter


def test_delete_current_requests_new_session(tmp_path, monkeypatch):
    """Confirm that deleting the active session requests a fresh chat"""
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda **kw: kw.get("default")), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    service = SimpleNamespace(delete=Mock())
    item = {"id": "current", "title": "Current", "working_dir": str(tmp_path)}

    async def run_overlay(*, overlay):
        """Request deletion through the panel"""
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="c-d", event=None)
        assert "Delete?" in overlay.render(width=100)
        overlay.handle_key(key="c-d", event=None)
        return await overlay.future

    shell = SimpleNamespace(app=None, ui=ui, run_overlay=run_overlay, overlay_budget=lambda: 22)

    with use_ui_settings(settings=settings):
        choice = asyncio.run(select_session_menu(sessions=[item], current_id="current", current_session=object(), working_dir=str(tmp_path), pinned=None, shell=shell, ui=ui, service=service))

    assert choice == -1
    service.delete.assert_not_called()


def test_delete_current_dispatches_without_saving(monkeypatch):
    """Pass the delete request to the active-session transition"""
    handler = AsyncMock()
    monkeypatch.setattr("necli.interfaces.cli.commands.slash_handler._handle_new_chat", handler)
    monkeypatch.setattr("necli.interfaces.cli.commands.slash_handler.reset_plan_panel", lambda **kwargs: None)
    state = SimpleNamespace(shell=None, projection=None)
    result = asyncio.run(handle_slash_result(act=SlashResult(do_new=True, delete_current=True), state=state))
    assert result
    handler.assert_awaited_once_with(state=state, delete_current=True)
