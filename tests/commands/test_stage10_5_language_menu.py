import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands.menus import lang as menu
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, lang: str) -> None:
        self.values = {"language": lang}
        self.writes = []

    def get(self, *, key: str, default: object = None) -> object:
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        self.writes.append((key, value))
        self.values[key] = value


def test_language_menu_changes_only_owned_settings(monkeypatch):
    settings = Settings("en")
    ui = SimpleNamespace(localization=Localization(settings=settings))
    other = Localization(settings=Settings("en"))
    shell = object()

    async def select_russian(**kwargs):
        assert kwargs["shell"] is shell
        assert kwargs["ui"] is ui
        assert kwargs["current"] == 0
        return 1

    monkeypatch.setattr(menu, "card_menu", select_russian)
    asyncio.run(menu.lang_interactive(services=object(), ui=ui, shell=shell))
    assert ui.localization.get_lang() == "ru"
    assert other.get_lang() == "en"


def test_language_menu_cancel_does_not_write(monkeypatch):
    settings = Settings("ru")
    ui = SimpleNamespace(localization=Localization(settings=settings))

    async def cancel(**kwargs):
        assert kwargs["current"] == 1
        return None

    monkeypatch.setattr(menu, "card_menu", cancel)
    asyncio.run(menu.lang_interactive(services=object(), ui=ui, shell=object()))
    assert settings.values["language"] == "ru"
    assert settings.writes == []
