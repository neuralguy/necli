import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.core.models.prompts import UserPrompt
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import prompt
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import strip_ansi
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language="ru"):
        self.data = {"language": language, "user_prompt_enabled": True, "symbols.separator": " · "}

    def get(self, *, key, default=None):
        return self.data.get(key, default)

    def set_value(self, *, key, value):
        self.data[key] = value


class Prompts:
    def __init__(self):
        self.prompts = {}
        self.active = None

    def list_user_prompts(self):
        return list(self.prompts.values())

    def get_active_user_prompt(self):
        return self.prompts.get(self.active)

    def create_user_prompt(self, *, name, text=""):
        result = UserPrompt(name=name, path=Path(name), text=text)
        self.prompts[name] = result
        return result

    def update_user_prompt(self, *, name, text):
        return self.create_user_prompt(name=name, text=text)

    def select_user_prompt(self, *, name):
        self.active = name

    def delete_user_prompt(self, *, name):
        del self.prompts[name]


def make_scope(lang="ru"):
    settings = Settings(lang)
    services = SimpleNamespace(settings=settings)
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )
    return services, ui, object(), Prompts()


def test_prompt_enable_toggle_and_cancel(monkeypatch):
    services, ui, shell, repo = make_scope()
    choices = iter([0, None])
    calls = []

    async def choose(**kwargs):
        calls.append(kwargs)
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(choices)

    monkeypatch.setattr(prompt, "card_menu", choose)
    asyncio.run(prompt.prompt_interactive(services=services, ui=ui, shell=shell, user_prompts=repo))
    assert services.settings.data["user_prompt_enabled"] is False
    assert calls[0]["title"] == ui.localization.t(key="prompt.title")
    assert calls[1]["items"][0]["label"] == ui.localization.t(key="prompt.enable")


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("enabled", [True, False])
def test_prompt_previews_and_creation_divider(monkeypatch, tmp_path, language, enabled):
    """Render inline previews without duplicating the enablement status"""
    services, _, _, repo = make_scope(lang=language)
    services.settings.set_value(key="user_prompt_enabled", value=enabled)
    settings = UiSettingsAdapter(general=services.settings, file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    shell = SimpleNamespace(overlay_budget=lambda: 40)
    repo.create_user_prompt(name="alpha", text="Check boundaries\nHidden second line")
    repo.create_user_prompt(name="beta", text="")
    repo.select_user_prompt(name="alpha")
    calls = []

    async def choose(**kwargs):
        """Capture and render the prompt panel with its real compact renderer"""
        calls.append(kwargs)
        overlay = CardMenu(**kwargs)

        with use_ui_settings(settings=ui.settings):
            rendered = strip_ansi(s=overlay.render(width=120))

        lines = rendered.splitlines()
        alpha = next(line for line in lines if "alpha" in line)
        beta = next(line for line in lines if "beta" in line)
        assert "Check boundaries" in alpha
        assert ui.localization.t(key="prompt.empty") in beta
        assert "Hidden second line" not in rendered
        assert ui.localization.t(key="prompt.enabled") not in rendered
        assert ui.localization.t(key="prompt.disabled") not in rendered
        assert ui.settings.get(key="menu_icons.enabled") in alpha
        create_index = next(index for index, line in enumerate(lines) if ui.localization.t(key="prompt.create") in line)
        assert "───" in lines[create_index - 1]
        return None

    monkeypatch.setattr(prompt, "card_menu", choose)
    asyncio.run(prompt.prompt_interactive(services=services, ui=ui, shell=shell, user_prompts=repo))
    assert calls[0]["items"][-1]["divider_before"] is True


@pytest.mark.parametrize("count", [0, 2])
def test_prompt_creation_row_keeps_its_action_index(monkeypatch, count):
    """Open creation from empty and populated libraries without shifting selection"""
    services, ui, shell, repo = make_scope()

    for index in range(count):
        repo.create_user_prompt(name=f"prompt-{index}", text="Instructions")

    choices = iter([count + 1, None])
    created = []

    async def choose(**kwargs):
        """Select the separated creation row and then close the panel"""
        assert kwargs["items"][-1]["divider_before"] is True
        return next(choices)

    async def create(**kwargs):
        """Record the repository supplied to the creation workflow"""
        created.append(kwargs["user_prompts"])

    monkeypatch.setattr(prompt, "card_menu", choose)
    monkeypatch.setattr(prompt, "_create_prompt_interactive", create)
    asyncio.run(prompt.prompt_interactive(services=services, ui=ui, shell=shell, user_prompts=repo))
    assert created == [repo]


def test_create_prompt_validates_and_uses_owned_ui(monkeypatch):
    services, ui, shell, repo = make_scope("en")
    answers = iter(["alpha", "body"])

    async def ask(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        if "validate" in kwargs:
            assert kwargs["validate"]("../invalid") is not None
            assert kwargs["validate"]("alpha") is None
        return next(answers)

    monkeypatch.setattr(prompt, "ask_text", ask)
    asyncio.run(
        prompt._create_prompt_interactive(services=services, ui=ui, shell=shell, user_prompts=repo)
    )
    assert repo.prompts["alpha"].text == "body"


@pytest.mark.parametrize("selection, expected", [(0, "selected"), (1, "edited"), (2, "deleted")])
def test_prompt_actions(monkeypatch, selection, expected):
    services, ui, shell, repo = make_scope()
    item = repo.create_user_prompt(name="alpha", text="first")

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return selection

    async def ask(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return "revised"

    async def confirm(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return True

    monkeypatch.setattr(prompt, "card_menu", choose)
    monkeypatch.setattr(prompt, "ask_text", ask)
    monkeypatch.setattr(prompt, "confirm_delete", confirm)
    asyncio.run(
        prompt._prompt_action(
            prompt=item, active_name="", services=services, ui=ui, shell=shell, user_prompts=repo
        )
    )
    if expected == "selected":
        assert repo.active == "alpha"
    elif expected == "edited":
        assert repo.prompts["alpha"].text == "revised"
    else:
        assert "alpha" not in repo.prompts


def test_two_locales_do_not_share_global_ui():
    _, russian, _, repo = make_scope("ru")
    _, english, _, _ = make_scope("en")
    assert prompt._prompt_name_error("", user_prompts=repo, ui=russian) == russian.localization.t(
        key="prompt.name_invalid"
    )
    assert prompt._prompt_name_error("", user_prompts=repo, ui=english) == english.localization.t(
        key="prompt.name_invalid"
    )
    assert russian.localization.get_lang() != english.localization.get_lang()
