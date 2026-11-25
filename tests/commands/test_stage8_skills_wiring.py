import asyncio
from types import SimpleNamespace

import pytest

from necli.bootstrap.observability import create_diagnostics
from necli.bootstrap.skills import create_skill_service
from necli.infrastructure.configuration import paths as config_paths
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.interfaces.cli.commands.menus import skills as skills_menu
from necli.interfaces.cli.commands.slash import _handle_slash
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization
from necli.resources.prompts.skills import format_skill_activation, format_skill_deactivation


@pytest.fixture
def skills_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config_paths, "USER_SKILLS_DIR", tmp_path / "skills")
    repository = FilesystemSkillRepository()

    def new_service():
        return create_skill_service(repository=repository, diagnostics=create_diagnostics())

    service = new_service()
    service.create(name="probe", description="d", body="Probe body")
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    ui = UiDependencies(
        settings=settings, localization=Localization(settings=settings), display=None
    )
    shell = SimpleNamespace(ui=ui)
    services = SimpleNamespace(
        tools=object(),
        integrations=object(),
        diagnostics=SimpleNamespace(record=lambda **kwargs: None),
    )
    return new_service, service, shell, services


def _dispatch(service, shell, services):
    return asyncio.run(
        _handle_slash(
            cmd="/skills",
            model="test",
            session=SimpleNamespace(),
            skills=service,
            services=services,
            shell=shell,
        )
    )


def test_skills_menu_marks_active_and_queues_model_instructions(skills_env, monkeypatch):
    _, service, shell, services = skills_env
    choices = iter(("probe", "toggle", None))
    seen = []

    async def choose(**kwargs):
        seen.append(kwargs)
        next_choice = next(choices)
        if next_choice == "probe":
            return next(
                index for index, item in enumerate(kwargs["items"]) if item["label"] == "probe"
            )
        if next_choice == "toggle":
            return next(
                index
                for index, item in enumerate(kwargs["items"])
                if item.get("action") == "toggle"
            )
        return None

    monkeypatch.setattr(skills_menu, "card_menu", choose)
    result = _dispatch(service, shell, services)
    assert result.do_new is False
    assert service.is_active(name="probe")
    assert any(item["label"] == "probe" for item in seen[0]["items"])
    assert seen[1]["items"][0]["action"] == "toggle"
    assert seen[1]["items"][0]["icon"] == "●"
    instructions = service.consume_messages()
    assert instructions == [format_skill_activation(name="probe", body="Probe body")]
    assert service.consume_messages() == []


def test_skills_menu_deactivation_queues_deactivation_notice(skills_env, monkeypatch):
    _, service, shell, services = skills_env
    service.activate(name="probe")
    service.consume_messages()
    choices = iter(("probe", "toggle", None))
    seen = []

    async def choose(**kwargs):
        seen.append(kwargs)
        next_choice = next(choices)
        if next_choice == "probe":
            return next(
                index for index, item in enumerate(kwargs["items"]) if item["label"] == "probe"
            )
        if next_choice == "toggle":
            return next(
                index
                for index, item in enumerate(kwargs["items"])
                if item.get("action") == "toggle"
            )
        return None

    monkeypatch.setattr(skills_menu, "card_menu", choose)
    result = _dispatch(service, shell, services)
    assert result.do_new is False
    assert not service.is_active(name="probe")
    assert seen[1]["items"][0]["icon"] == "○"
    assert service.consume_messages() == [format_skill_deactivation(name="probe")]


def test_two_runs_share_repository_not_activation_state(skills_env):
    new_service, first, _, _ = skills_env
    second = new_service()
    first.activate(name="probe")
    second.activate(name="probe")
    expected = [format_skill_activation(name="probe", body="Probe body")]
    assert first.state.pending_messages == expected
    assert second.state.pending_messages == expected
    first.reset()  # /new resets only the active run's skill state.
    assert not first.is_active(name="probe")
    assert first.consume_messages() == []
    assert second.is_active(name="probe")
    assert second.consume_messages() == expected
    assert first.repository is second.repository
