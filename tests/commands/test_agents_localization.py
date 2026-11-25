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
async def test_system_details_localize_defaults_and_preserve_effort_ids(tmp_path, monkeypatch, language):
    """Translate role details and persist technical effort values unchanged"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    ui = SimpleNamespace(localization=Localization(settings=Settings(language=language)))
    menu = AsyncMock(side_effect=[1, 3, 0, None, None])
    picker = AsyncMock(return_value=0)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)
    monkeypatch.setattr(target=agents, name="select_api_model_menu", value=picker)
    monkeypatch.setattr(target=agents, name="_available_models", value=Mock(return_value=([], None, [])))
    original = service.load(name="verify")

    await agents._preset_detail_menu(preset=original, service=service, tools=Mock(), services=Mock(), shell=Mock(), ui=ui)

    detail = menu.call_args_list[0].kwargs
    assert detail["title"] == f"{ui.localization.t(key='presets.role_verify')} (verify)"
    assert detail["facts"] == [ui.localization.t(key="presets.role_verify_description")]
    assert detail["items"][0]["badge"] == ui.localization.t(key="presets.model_default")
    assert detail["items"][1]["badge"] == ui.localization.t(key="params.effort_default")
    assert [item["label"] for item in menu.call_args_list[1].kwargs["items"]] == [
        ui.localization.t(key=f"params.effort_{effort}")
        for effort in ("default", "low", "medium", "high", "xhigh", "max")
    ]
    assert picker.call_args.kwargs["api_models"][0].display_name == ui.localization.t(key="presets.model_default")
    assert picker.call_args.kwargs["group_labels"] == [ui.localization.t(key="presets.model_default")]
    restored = service.load(name="verify")
    assert restored.effort == "high"
    assert restored.model is None
    assert restored.body == original.body


@pytest.mark.parametrize(argnames="language", argvalues=["ru", "en"])
@pytest.mark.asyncio
async def test_user_details_keep_authored_text_and_concrete_model(tmp_path, monkeypatch, language):
    """Keep user metadata and instructions intact in either interface language"""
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
async def test_base_role_labels_localize_and_cancel_does_not_create(tmp_path, monkeypatch, language):
    """Translate base choices without writing a role when selection is cancelled"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    ui = SimpleNamespace(localization=Localization(settings=Settings(language=language)))
    menu = AsyncMock(return_value=None)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)
    monkeypatch.setattr(target=agents.overlays, name="ask_text", value=AsyncMock(return_value="audit"))

    await agents._preset_create_interactive(service=service, shell=Mock(), ui=ui)

    assert [item["label"] for item in menu.call_args.kwargs["items"]] == [
        f"{ui.localization.t(key=f'presets.role_{base}')} ({base})"
        for base in ("scout", "implement", "verify")
    ]
    assert service.load(name="audit") is None
