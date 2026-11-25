from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands.menus import proxy
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class MemorySettings:
    def __init__(self, language: str):
        self.data = {"language": language, "proxy": ""}

    def get(self, *, key: str, default: object = None) -> object:
        return self.data.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        self.data[key] = value


def make_scope(language: str):
    settings = MemorySettings(language)
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )
    shell = object()
    invalidations = []
    services = SimpleNamespace(
        settings=settings,
        runtime=SimpleNamespace(invalidate_model=lambda: invalidations.append(True)),
    )
    return services, ui, shell, invalidations


def test_proxy_menu_cancel_preserves_each_scope_and_passes_dependencies(monkeypatch):
    scopes = [make_scope("ru"), make_scope("en")]
    rendered = []

    async def choose(**kwargs):
        rendered.append(kwargs)
        return None

    monkeypatch.setattr(target=proxy.overlays, name="settings_menu", value=choose)
    for services, ui, shell, invalidations in scopes:
        asyncio.run(proxy.proxy_interactive(services=services, ui=ui, shell=shell))
        assert rendered[-1]["shell"] is shell
        assert rendered[-1]["ui"] is ui
        assert invalidations == []


def test_proxy_editor_validates_and_persists_with_owned_dependencies(monkeypatch):
    services, ui, shell, invalidations = make_scope("ru")
    menus = iter([0, None])

    async def choose(**kwargs):
        assert kwargs["shell"] is shell
        assert kwargs["ui"] is ui
        return next(menus)

    async def input_text(**kwargs):
        assert kwargs["shell"] is shell
        assert kwargs["ui"] is ui
        assert kwargs["validate"]("ftp://invalid") is not None
        assert kwargs["validate"]("socks5://localhost:1080") is None
        return "socks5://localhost:1080"

    monkeypatch.setattr(target=proxy.overlays, name="settings_menu", value=choose)
    monkeypatch.setattr(proxy.overlays, "ask_text", input_text)
    asyncio.run(proxy.proxy_interactive(services=services, ui=ui, shell=shell))
    assert services.settings.get(key="proxy") == "socks5://localhost:1080"
    assert len(invalidations) == 1


def test_proxy_clear_resets_settings_and_invalidates_model(monkeypatch):
    services, ui, shell, invalidations = make_scope("en")
    services.settings.set_value(key="proxy", value="https://old.invalid")
    menus = iter([1, None])

    async def choose(**kwargs):
        return next(menus)

    monkeypatch.setattr(target=proxy.overlays, name="settings_menu", value=choose)
    asyncio.run(proxy.proxy_interactive(services=services, ui=ui, shell=shell))
    assert services.settings.get(key="proxy") == ""
    assert invalidations == [True]

