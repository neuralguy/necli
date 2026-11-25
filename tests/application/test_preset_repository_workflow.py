from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import necli.infrastructure.presets.filesystem as preset_filesystem
from necli.application.presets.service import AgentPresetService
from necli.bootstrap.presets import create_preset_service
from necli.core.models.providers import ModelConfigurationView
from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository
from necli.interfaces.cli.commands.menus import agents


def test_service_uses_injected_repository() -> None:
    """Delegate user role operations and execution configuration"""
    repository = Mock()
    service = AgentPresetService(repository=repository)
    service.create(name="audit", description="Review", body="Check API", base="verify", model="main")
    repository.create.assert_called_once_with(name="audit", description="Review", body="Check API", base="verify", model="main", provider=None, effort="default", tools=None)
    service.configure(name="verify", model=None, effort="high", tools=("read",))
    repository.configure.assert_called_once_with(name="verify", model=None, effort="high", tools=("read",), provider=None)
    service.remove(name="audit")
    repository.remove.assert_called_once_with(name="audit")


@pytest.mark.parametrize("name", ["verify", "audit"])
def test_provider_roundtrip_and_other_settings(tmp_path, name):
    """Preserve provider selections across persistence and unrelated settings edits"""
    repository = FilesystemAgentPresetRepository(directory=tmp_path / "agents")

    if name == "audit":
        repository.create(name=name, description="Audit", body="Review", provider="chatgpt-2", model="shared")
    else:
        repository.configure(name=name, provider="chatgpt-2", model="shared", effort="default", tools=None)

    repository.configure(name=name, model="shared", effort="high", tools=("read",))
    restored = FilesystemAgentPresetRepository(directory=repository.directory).load(name=name)
    assert (restored.provider, restored.model, restored.effort, restored.tools) == ("chatgpt-2", "shared", "high", ("read",))
    assert repository.configure(name=name, model=None, effort="high", tools=None).provider is None


@pytest.mark.asyncio
async def test_model_menu_persists_selected_provider_for_duplicate_ids(tmp_path, monkeypatch):
    """Keep provider identity when selecting identical model IDs and clear defaults"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    models = [ModelConfigurationView(provider_id=p, model_id="shared", display_name="shared", context_window=0, input_price=0, output_price=0) for p in ("nararouter", "chatgpt")]
    monkeypatch.setattr(agents, "_available_models", lambda **kw: (models.copy(), None, ["n", "c"]))
    monkeypatch.setattr(agents, "card_menu", AsyncMock(side_effect=[0, 0, 0, None]))
    picker = AsyncMock(side_effect=[1, 0, 2])
    monkeypatch.setattr(agents, "select_api_model_menu", picker)
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key))
    await agents._preset_detail_menu(preset=service.load(name="scout"), service=service, tools=Mock(), services=Mock(), shell=Mock(), ui=ui)
    assert picker.call_args_list[1].kwargs["current_provider_id"] == "chatgpt"
    assert picker.call_args_list[2].kwargs["current_provider_id"] == "nararouter"
    assert (service.load(name="scout").provider, service.load(name="scout").model) == (None, None)


def test_filesystem_profile_crud(tmp_path: Path) -> None:
    """Persist user instructions and independent execution settings"""
    repository = FilesystemAgentPresetRepository(directory=tmp_path / "agents")
    profile = repository.create(name="audit", description="Review", body="Check API", base="verify", model="main", effort="high", tools=("read", "shell"))
    assert repository.list()[-1] == profile
    assert repository.load(name=" audit ") == profile
    updated = repository.configure(name="audit", model=None, effort="default", tools=())
    assert updated.body == profile.body
    assert updated.base == "verify"
    assert updated.tools == ()
    assert repository.load(name="audit") == updated
    assert repository.remove(name="audit")
    assert repository.load(name="audit") is None


def test_system_settings_do_not_change_instructions(tmp_path: Path) -> None:
    """Keep bundled roles immutable while persisting their configuration"""
    repository = FilesystemAgentPresetRepository(directory=tmp_path / "agents")
    original = repository.load(name="verify")
    updated = repository.configure(name="verify", model="review-model", effort="xhigh", tools=("read", "shell"))
    assert updated.system
    assert updated.body == original.body
    assert updated.model == "review-model"
    assert updated.effort == "xhigh"
    assert updated.tools == ("read", "shell")
    assert not (updated.path / "AGENT.md").exists()
    assert FilesystemAgentPresetRepository(directory=repository.directory).load(name="verify") == updated

    with pytest.raises(expected_exception=ValueError, match="read-only"):
        repository.remove(name="verify")

    with pytest.raises(expected_exception=ValueError, match="read-only"):
        repository.create(name="verify", description="replace", body="replace")




@pytest.mark.asyncio
async def test_verify_menu_only_has_execution_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose model, effort and tools without an automatic review limit"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))
    menu = AsyncMock(return_value=None)
    monkeypatch.setattr(target=agents, name="card_menu", value=menu)
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key))
    await agents._preset_detail_menu(preset=service.load(name="verify"), service=service, tools=Mock(), services=Mock(), shell=Mock(), ui=ui)
    assert [item["label"] for item in menu.call_args.kwargs["items"]] == ["presets.model_prompt", "params.reasoning_effort_title", "presets.tools"]


def test_normalization(tmp_path: Path) -> None:
    """Normalize multiline metadata and trim profile instructions"""
    repository = FilesystemAgentPresetRepository(directory=tmp_path / "agents")
    profile = repository.create(name="builder", description="multi\nline", body="  body  ", model="  main \n")
    assert profile.description == "multi line"
    assert profile.body == "body"
    assert profile.model == "main"
    assert repository.load(name="builder") == profile


@pytest.mark.parametrize("name", ("../escape", "scout", "implement", "verify", "merge"))
def test_unsafe_or_system_profile_creation_is_rejected(tmp_path: Path, name: str) -> None:
    """Reject unsafe paths and reserved system role names"""
    service = AgentPresetService(repository=FilesystemAgentPresetRepository(directory=tmp_path / "agents"))

    with pytest.raises(expected_exception=ValueError):
        service.create(name=name, description="Profile", body="Instructions")

    assert all(preset.system for preset in service.list())


def test_composition_uses_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compose persistent user roles and always-available system roles"""
    monkeypatch.setattr(target=preset_filesystem, name="BASE_DIR", value=tmp_path)
    service = create_preset_service()
    assert service.repository.directory == tmp_path / "agents"
    assert [preset.name for preset in service.list()] == ["scout", "implement", "verify", "merge"]
    assert all(preset.system for preset in service.list())
    profile = service.create(name="audit", description="Review", body="Check API", base="verify")
    assert create_preset_service().load(name="audit") == profile
    assert service.remove(name="audit")
    assert len(create_preset_service().list()) == 4
