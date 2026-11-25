from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, lang="ru"):
        self.data = {"language": lang, "active_api": "routers", "active_api_model": "router-1", "symbols.separator": " · "}

    def get(self, *, key, default=None):
        return self.data.get(key, default)

    def set_value(self, *, key, value):
        self.data[key] = value


def _scope():
    from necli.interfaces.cli.commands.menus import routers

    settings = Settings()
    ui = UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    )
    shell = object()
    model1 = SimpleNamespace(model_id="m1", display_name="Model One", input_price=1, output_price=2)
    model2 = SimpleNamespace(model_id="m2", display_name="Model Two", input_price=1, output_price=2)
    providers = [
        SimpleNamespace(
            descriptor=SimpleNamespace(
                id="a", name="A", capabilities=SimpleNamespace(composite=False)
            ),
            models=[model1],
            enabled=True,
        ),
        SimpleNamespace(
            descriptor=SimpleNamespace(
                id="b", name="B", capabilities=SimpleNamespace(composite=False)
            ),
            models=[model2],
            enabled=True,
        ),
    ]
    config = {
        "id": "router-1",
        "name": "Fallback",
        "routes": [{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m2"}],
        "mode": "sequential",
        "decision_route": None,
        "routing_hint": "",
        "timeout_seconds": None,
    }
    records = []
    state = [config]

    def execute(command):
        records.append(command)
        if command.action == "router_balance":
            return 0
        if command.action == "router_remove":
            state.clear()
        return None

    provider_service = SimpleNamespace(
        list_providers=lambda: providers,
        get_provider=lambda *, provider_id: next(
            (p for p in providers if p.descriptor.id == provider_id), None
        ),
        routers=lambda: state,
        execute=execute,
    )
    invalidations = []
    services = SimpleNamespace(
        settings=settings,
        providers=provider_service,
        runtime=SimpleNamespace(invalidate_model=lambda: invalidations.append(True)),
    )
    return routers, services, ui, shell, records, invalidations


def test_router_list_cancel_uses_injected_locale_and_shell(monkeypatch):
    routers, services, ui, shell, _records, invalidations = _scope()
    captured = []

    async def choose(**kwargs):
        captured.append(kwargs)
        return None

    monkeypatch.setattr(routers, "card_menu", choose)
    asyncio.run(routers.routers_interactive(services=services, ui=ui, shell=shell))
    assert captured[0]["shell"] is shell
    assert captured[0]["ui"] is ui
    assert captured[0]["title"] == ui.localization.t(key="routers.title")
    assert not invalidations


def test_router_route_picker_preserves_enabled_models(monkeypatch):
    routers, services, ui, shell, _records, _invalidations = _scope()
    captured = []

    async def choose(**kwargs):
        captured.append(kwargs)
        return 0, {0, 1}

    monkeypatch.setattr(routers, "card_menu", choose)
    selected = asyncio.run(routers._pick_routes(services=services, ui=ui, shell=shell))
    assert selected == [
        {"provider_id": "a", "model_id": "m1"},
        {"provider_id": "b", "model_id": "m2"},
    ]
    assert captured[0]["shell"] is shell
    assert captured[0]["title"] == ui.localization.t(key="routers.pick_models")


def test_router_select_automatic_mode(monkeypatch):
    """Expose all three modes and persist the selected automatic mode"""
    routers, services, ui, shell, records, invalidations = _scope()
    actions = iter([4, 2, None])
    captured = []

    async def choose(**kwargs):
        """Select automatic mode before closing the detail menu"""
        captured.append(kwargs)
        return next(actions)

    monkeypatch.setattr(routers, "card_menu", choose)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert len(captured[1]["items"]) == 3
    assert any(command.action == "router_settings" and command.values == {"mode": "automatic"} for command in records)
    assert invalidations == [True]


def test_router_automatic_guidance_and_helper(monkeypatch):
    """Persist cleared guidance and restore dynamic helper selection"""
    routers, services, ui, shell, records, invalidations = _scope()
    services.providers.routers()[0]["mode"] = "automatic"
    actions = iter([7, 6, 0, None])

    async def choose(**kwargs):
        """Open guidance and helper controls"""
        return next(actions)

    async def text(**kwargs):
        """Clear the routing guidance"""
        return "-"

    monkeypatch.setattr(routers, "card_menu", choose)
    monkeypatch.setattr(routers.overlays, "ask_text", text)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert [command.values for command in records if command.action == "router_settings"] == [{"routing_hint": ""}, {"decision_route": None}]
    assert invalidations == [True, True]


def test_router_delete_restores_first_provider_and_invalidates(monkeypatch):
    routers, services, ui, shell, records, invalidations = _scope()
    actions = iter([5])  # 2 route rows, action index +3 is delete

    async def choose(**kwargs):
        assert kwargs["shell"] is shell
        return next(actions)

    async def confirm(**kwargs):
        assert kwargs["ui"] is ui
        assert kwargs["shell"] is shell
        return True

    monkeypatch.setattr(routers, "card_menu", choose)
    monkeypatch.setattr(routers, "confirm_delete", confirm)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert services.settings.get(key="active_api") == "a"
    assert services.settings.get(key="active_api_model") == "m1"
    assert invalidations == [True]
    assert any(c.action == "router_remove" for c in records)
