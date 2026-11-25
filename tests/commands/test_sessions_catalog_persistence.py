import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from necli.bootstrap.session import create_session_service
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.interfaces.cli.commands.definitions.session import sessions
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.localization import Localization


def test_catalog_with_real_persistence(tmp_path):
    """Rename and delete real session files through catalog keyboard actions"""
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    first = service.create(working_dir=str(tmp_path))
    first.add_user_message(content="first question")
    first.add_assistant_message(content="secret needle", model="model", usage={"input": 12345, "output": 3000})
    service.save(session=first)
    second = service.create(working_dir=str(tmp_path))
    second.add_user_message(content="second question")
    service.save(session=second)
    ui_settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda **kw: kw.get("default")), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=ui_settings, localization=Localization(settings=ui_settings), display=SimpleNamespace())
    calls = 0

    async def ask_text(**kwargs):
        """Supply a new saved title"""
        return "New title"

    async def run_overlay(*, overlay):
        """Drive the actual catalog overlay"""
        nonlocal calls
        calls += 1
        overlay.future = asyncio.get_running_loop().create_future()

        if calls == 1:
            for key in "scrt ndl":
                overlay.handle_key(key=key, event=None)

            assert overlay.total == 0
            overlay.handle_key(key="escape", event=None)

            for key in "frst qstn":
                overlay.handle_key(key=key, event=None)

            assert overlay.total == 1
            assert "15K" in overlay.render(width=100)
            overlay.handle_key(key="escape", event=None)
            overlay.handle_key(key="down", event=None)
            overlay.handle_key(key="c-r", event=None)
        elif calls == 2:
            assert "New title" in overlay.render(width=100)
            assert service.load(session_id=first.id).title == "New title"
            overlay.handle_key(key="c-d", event=None)
            overlay.handle_key(key="c-d", event=None)
            assert not overlay.future.done()
            assert not service.location(session=first).exists()
            assert overlay.total == 1
            overlay.handle_key(key="escape", event=None)
        else:
            raise AssertionError("Deletion reopened the catalog")

        return await overlay.future

    shell = SimpleNamespace(app=None, ui=ui, run_overlay=run_overlay, overlay_budget=lambda: 22)
    context = SimpleNamespace(session=second, shell=shell, services=SimpleNamespace(sessions=service, pinned=None))

    with use_ui_settings(settings=ui_settings), patch("necli.interfaces.cli.ui.menu.ask_text", ask_text):
        result = asyncio.run(sessions(context=context))

    assert result.switch_session is None
    assert service.load(session_id=second.id) is not None


def test_delete_refuses_database_files(tmp_path):
    """Keep a session intact if it contains a database"""
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    session = service.create(working_dir=str(tmp_path))
    session.add_user_message(content="question")
    service.save(session=session)
    database = service.location(session=session) / "state.sqlite3"
    database.touch()

    with pytest.raises(ValueError):
        service.delete(session_id=session.id)

    assert database.exists()
    assert service.load(session_id=session.id) is not None
