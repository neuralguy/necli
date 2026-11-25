from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.presets.service import AgentPresetService
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository
from necli.interfaces.cli.commands.menus import agents
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings


@pytest.mark.parametrize(argnames="language", argvalues=["ru", "en"])
@pytest.mark.asyncio
async def test_system_effort_and_default_model_are_persisted(tmp_path, monkeypatch, language):
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    ui = SimpleNamespace(localization=Localization(settings=Settings(language=language)))
    menu = AsyncMock(side_effect=[1, 3, 0, None, None])
    picker = AsyncMock(return_value=0)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)
    monkeypatch.setattr(target=agents, name="select_api_model_menu", value=picker)
    monkeypatch.setattr(target=agents, name="_available_models", value=Mock(return_value=([], None, [])))
    original = service.load(name="verify")

    await agents._preset_detail_menu(preset=original, service=service, tools=Mock(), services=Mock(), shell=Mock(), ui=ui)

    restored = service.load(name="verify")
    assert restored.effort == "high"
    assert restored.model is None
    assert restored.body == original.body


@pytest.mark.parametrize(argnames="language", argvalues=["ru", "en"])
@pytest.mark.asyncio
async def test_user_details_show_authored_text_and_provider_model(tmp_path, monkeypatch, language):
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    preset = service.create(name="audit", description="Custom description", body="Custom instructions", provider="provider", model="model")
    ui = SimpleNamespace(localization=Localization(settings=Settings(language=language)))
    menu = AsyncMock(return_value=None)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)

    await agents._preset_detail_menu(preset=preset, service=service, tools=Mock(), services=Mock(), shell=Mock(), ui=ui)

    assert menu.call_args.kwargs["title"] == "audit"
    assert menu.call_args.kwargs["facts"] == ["Custom description", "Custom instructions"]
    assert menu.call_args.kwargs["items"][0]["badge"] == "provider/model"


@pytest.mark.parametrize(argnames="language", argvalues=["ru", "en"])
@pytest.mark.asyncio
async def test_cancelling_base_selection_does_not_create_role(tmp_path, monkeypatch, language):
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    ui = SimpleNamespace(localization=Localization(settings=Settings(language=language)))
    menu = AsyncMock(return_value=None)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)
    monkeypatch.setattr(target=agents.overlays, name="ask_text", value=AsyncMock(return_value="audit"))

    await agents._preset_create_interactive(service=service, shell=Mock(), ui=ui)

    assert service.load(name="audit") is None
