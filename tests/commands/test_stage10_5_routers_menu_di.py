from __future__ import annotations

import asyncio
from types import SimpleNamespace

from necli.application.tools.service import ToolService
from necli.core.models.mode import AgentMode
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.files.read import TOOL as READ_TOOL
from necli.infrastructure.tools.finish import TOOL as FINISH_TOOL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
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
                id="a", name="A", capabilities=SimpleNamespace(composite=False, usage_reporting=False)
            ),
            models=[model1],
            enabled=True,
        ),
        SimpleNamespace(
            descriptor=SimpleNamespace(
                id="b", name="B", capabilities=SimpleNamespace(composite=False, usage_reporting=False)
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


def test_router_list_cancel_passes_ui_and_shell_without_invalidation(monkeypatch):
    routers, services, ui, shell, _records, invalidations = _scope()
    captured = []

    async def choose(**kwargs):
        """Capture menu arguments and cancel"""
        captured.append(kwargs)
        return None

    monkeypatch.setattr(routers, "card_menu", choose)
    asyncio.run(routers.routers_interactive(services=services, ui=ui, shell=shell))
    assert captured[0]["shell"] is shell
    assert captured[0]["ui"] is ui
    assert not invalidations


def test_router_route_picker_preserves_enabled_models(monkeypatch):
    routers, services, ui, shell, _records, _invalidations = _scope()
    captured = []

    async def choose(**kwargs):
        """Capture menu arguments and select both routes"""
        captured.append(kwargs)
        return 0, {0, 1}

    monkeypatch.setattr(routers, "card_menu", choose)
    selected = asyncio.run(routers._pick_routes(services=services, ui=ui, shell=shell))
    assert selected == [
        {"provider_id": "a", "model_id": "m1"},
        {"provider_id": "b", "model_id": "m2"},
    ]
    assert captured[0]["shell"] is shell
    assert captured[0]["multi"] is True


def test_router_detail_shows_subscription_usage(monkeypatch):
    """Show cached subscription percentages for authenticated routes only"""
    routers, services, ui, shell, _records, _invalidations = _scope()
    provider = services.providers.list_providers()[0]
    provider.descriptor.capabilities.usage_reporting = True
    provider.authenticated = True
    services.providers.usage = lambda *, provider_id: SimpleNamespace(values={
        "five_hour_remaining_percent": 80,
        "remaining_percent": 45,
    })
    captured = []

    async def choose(**kwargs):
        """Capture the router detail menu"""
        captured.append(kwargs)
        return None

    monkeypatch.setattr(routers, "card_menu", choose)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert "80%-5h|45%-1w" in captured[0]["items"][0]["badge"]
    assert "%" not in captured[0]["items"][1]["badge"]
    provider.authenticated = False
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert "%" not in captured[1]["items"][0]["badge"]


def test_router_select_automatic_mode(monkeypatch):
    """Expose all three modes and persist the selected automatic mode"""
    routers, services, ui, shell, records, invalidations = _scope()
    actions = iter([4, 2, None])
    async def choose(**kwargs):
        """Select automatic mode before closing the detail menu"""
        return next(actions)

    monkeypatch.setattr(routers, "card_menu", choose)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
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
    assert [command.values for command in records if command.action == "router_settings"] == [{"routing_hint": ""}, {"decision_route": None, "decision_kind": "model"}]
    assert invalidations == [True, True]


def test_router_jev_key_is_masked(monkeypatch):
    """Select Jev and request its key through the password overlay"""
    routers, services, ui, shell, records, _ = _scope()
    services.providers.routers()[0]["mode"] = "automatic"
    actions = iter([6, 2, None])
    prompts = []

    async def choose(**kwargs):
        """Select the Jev decision option"""
        return next(actions)

    async def text(**kwargs):
        """Capture password input options"""
        prompts.append(kwargs)
        return "secret"

    monkeypatch.setattr(routers, "card_menu", choose)
    monkeypatch.setattr(routers.overlays, "ask_text", text)
    asyncio.run(routers._router_detail(services=services, router_id="router-1", ui=ui, shell=shell))
    assert prompts[0]["password"] is True
    assert [command.values for command in records if command.action == "router_settings"] == [{"decision_kind": "jev", "jev_api_key": "secret"}]


def test_tools_toggle_directly_with_enter():
    """Hide the finish tool and toggle a configurable tool in the same overlay"""
    from necli.interfaces.cli.commands.menus import tools

    settings = Settings()
    registry = ToolRegistry()
    registry.register(tool=FINISH_TOOL)
    registry.register(tool=READ_TOOL)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    service = ToolService(catalog=catalog, settings=settings)
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kwargs: key), settings=SimpleNamespace(get=lambda *, key: " · "))
    overlay = tools.ToolsMenu(services=SimpleNamespace(tools=service), shell=object(), ui=ui)
    assert [item["label"] for item in overlay.items] == ["read"]
    initial_version = overlay.version()
    overlay.handle_key(key="enter", event=None)
    assert overlay.version() != initial_version
    assert settings.get(key="disabled_tools") == ["read"]
    assert [item["label"] for item in overlay.items] == ["read"]
    assert [item.name for item in catalog.descriptors(mode=AgentMode.AGENT)] == ["finish"]
    overlay.handle_key(key="enter", event=None)
    assert settings.get(key="disabled_tools") == []


def test_router_picker_toggles_filtered_model_using_original_indices(tmp_path):
    """Toggle a filtered model while retaining original selection indices"""
    from necli.infrastructure.configuration.ui import UiSettingsAdapter
    from necli.interfaces.cli.commands.menus._style import CardMenu
    from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings

    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    shell = SimpleNamespace(overlay_budget=lambda: 20, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    overlay = CardMenu(items=[{"label": "First"}, {"label": "Second"}], shell=shell, ui=ui, title="Models", framed=True, multi=True, split_focus=True, checked={0})

    with use_ui_settings(settings=settings):
        overlay.on_text_changed(text="Second")
        overlay.handle_key(key="space", event=None)
        assert overlay.checked == {0, 1}
        assert overlay._original_index() == 1


def test_tools_toggle_in_terminal(tmp_path):
    """Toggle the first tool through the terminal and persist the change"""
    import json
    import os
    import time

    from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("READY", []))

    try:
        rig.start(timeout=30)
        rig.send(text="/tools")
        rig.until(predicate=lambda: b"create_file" in rig.output, timeout=15)
        os.write(rig.master, b"create_file")
        time.sleep(1)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: "create_file" in json.loads((rig.home / "config.json").read_text()).get("disabled_tools", []), timeout=15)
        time.sleep(1)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: "create_file" not in json.loads((rig.home / "config.json").read_text()).get("disabled_tools", []), timeout=15)
    finally:
        rig.close()


def test_router_delete_restores_first_provider_and_invalidates(monkeypatch):
    routers, services, ui, shell, records, invalidations = _scope()
    actions = iter([5])  # 2 route rows, action index +3 is delete

    async def choose(**kwargs):
        """Check the shell and select the delete action"""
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
