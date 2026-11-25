import asyncio
from pathlib import Path
from types import SimpleNamespace

from necli.core.models.skills import SkillInfo, SkillSummary
from necli.interfaces.cli.commands.menus import skills as menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language: str):
        self.data = {"language": language}

    def get(self, *, key, default=None):
        return self.data.get(key, default)

    def set_value(self, *, key, value):
        self.data[key] = value


class Skills:
    def __init__(self):
        self.known: dict[str, SkillInfo] = {}
        self.enabled: set[str] = set()
        self.removed: list[str] = []

    @property
    def user_directory(self):
        return Path("/tmp/user-skills")

    def list(self):
        return [
            SkillSummary(name=s.name, description=s.description, path=str(s.path))
            for s in self.known.values()
        ]

    def is_active(self, *, name):
        return name in self.enabled

    def is_user(self, *, skill):
        return True

    def load(self, *, name):
        return self.known.get(name)

    def activate(self, *, name):
        self.enabled.add(name)

    def deactivate(self, *, name):
        self.enabled.discard(name)

    def remove(self, *, name):
        self.removed.append(name)
        self.known.pop(name)

    def create(self, *, name, description, body):
        skill = SkillInfo(name=name, description=description, path=Path("/tmp") / name, body=body)
        self.known[name] = skill
        return skill


def scope(language="ru"):
    settings = Settings(language)
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )
    return ui, object(), Skills()


def test_empty_skills_creation_and_cancel(monkeypatch):
    ui, shell, service = scope("ru")
    choices = iter([0, None])
    answers = iter(["build", "Build files"])
    edited = []

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(choices)

    async def ask(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(answers)

    async def editor(*, path):
        edited.append(path)

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "ask_text", ask)
    monkeypatch.setattr(menu, "open_in_editor", editor)
    asyncio.run(menu.skills_interactive(service=service, ui=ui, shell=shell))

    assert "build" in service.known
    assert edited == ["/tmp/build/SKILL.md"]


def test_enabling_existing_skill(monkeypatch):
    ui, shell, service = scope()
    skill = service.create(name="build", description="helper", body="instructions")
    choices = iter([0, 0])
    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(choices)

    monkeypatch.setattr(menu, "card_menu", choose)
    asyncio.run(menu._skill_detail_menu(skill=skill, service=service, ui=ui, shell=shell))
    assert "build" in service.enabled


def test_skill_delete_confirmation_bound_to_shell(monkeypatch):
    ui, shell, service = scope()
    skill = service.create(name="build", description="", body="instructions")
    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return 2

    async def confirm(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return True

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "confirm_delete", confirm)
    asyncio.run(menu._skill_detail_menu(skill=skill, service=service, ui=ui, shell=shell))
    assert service.removed == ["build"]


def test_skill_edit_loads_changed_body(monkeypatch):
    ui, shell, service = scope()
    skill = service.create(name="build", description="", body="before")
    choices = iter([1, None])
    calls = []

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        calls.append(kwargs)
        return next(choices)

    async def editor(*, path):
        service.create(name="build", description="", body="after")

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "open_in_editor", editor)
    asyncio.run(menu._skill_detail_menu(skill=skill, service=service, ui=ui, shell=shell))
    assert calls[-1]["facts"][-1] == "after"


def test_user_directory_comes_from_repository(monkeypatch, tmp_path):
    from necli.application.skills.service import SkillService
    from necli.infrastructure.skills.filesystem import FilesystemSkillRepository

    repository = FilesystemSkillRepository()
    repository.user_dir = tmp_path / "custom-skills"
    monkeypatch.setattr(repository, "_discover", lambda: [])
    service = SkillService(
        repository=repository, formatter=SimpleNamespace(), diagnostics=SimpleNamespace()
    )
    ui, shell, _ = scope()
    seen = []

    async def choose(**kwargs):
        seen.append(kwargs)
        return None

    monkeypatch.setattr(menu, "card_menu", choose)
    asyncio.run(menu.skills_interactive(service=service, ui=ui, shell=shell))
    assert str(repository.user_dir) in seen[0]["facts"][0]
    assert not repository.user_dir.exists(), "Rendering must not create storage directories"
