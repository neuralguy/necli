from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands.menus import helpers
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self):
        self.values = {"language": "ru", "active_api": "provider"}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def scope():
    settings = Settings()
    model = SimpleNamespace(
        model_id="model", display_name="Sample", input_price=0, output_price=0, context_window=1024
    )
    provider = SimpleNamespace(
        descriptor=SimpleNamespace(
            id="provider", name="Provider", capabilities=SimpleNamespace(usage_reporting=False)
        ),
        enabled=True,
        models=[model],
    )
    providers = SimpleNamespace(
        list_providers=lambda: [provider],
        get_provider=lambda *, provider_id: provider if provider_id == "provider" else None,
        usage=lambda *, provider_id: SimpleNamespace(values={}),
    )
    services = SimpleNamespace(settings=settings, providers=providers)
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )
    shell = object()
    return services, ui, shell


def test_choose_helper_route_passes_ui_and_saves_selected_model(monkeypatch):
    services, ui, shell = scope()
    calls = []

    async def choose(**kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(helpers, "select_api_model_menu", choose)
    asyncio.run(helpers._choose_route(kind="helper", services=services, ui=ui, shell=shell))
    assert calls[0]["shell"] is shell
    assert calls[0]["ui"] is ui
    assert services.settings.get(key="helper_provider") == "provider"
    assert services.settings.get(key="helper_model") == "model"


def test_image_mode_settings_menu_passes_bound_ui(monkeypatch):
    services, ui, shell = scope()
    calls = []

    async def choose(**kwargs):
        calls.append(kwargs)
        return 1

    monkeypatch.setattr(helpers, "card_menu", choose)
    asyncio.run(helpers._choose_image_mode(services=services, ui=ui, shell=shell))
    assert calls[0]["shell"] is shell
    assert calls[0]["ui"] is ui
    assert services.settings.get(key="image_model_mode") == "all"


def test_action_route_selection_is_scoped(monkeypatch):
    services, ui, shell = scope()

    async def choose(**kwargs):
        assert kwargs["shell"] is shell
        assert kwargs["ui"] is ui
        return 1

    monkeypatch.setattr(helpers, "card_menu", choose)
    asyncio.run(helpers._choose_action_route(action="recap", services=services, ui=ui, shell=shell))
    assert services.settings.get(key="helper_recap") is True


def test_helper_root_menu_cancel_preserves_settings_and_passes_ui(monkeypatch):
    services, ui, shell = scope()
    calls = []
    initial_settings = services.settings.values.copy()

    async def choose(**kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(helpers, "card_menu", choose)
    asyncio.run(helpers.helpers_interactive(services=services, ui=ui, shell=shell))
    assert calls[0]["shell"] is shell
    assert calls[0]["ui"] is ui
    assert services.settings.values == initial_settings
