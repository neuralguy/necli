from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.telegram import routers_menu


@pytest.mark.parametrize("flow,answers,expected", [
    ("select_router_mode", ["bad", "3"], {"mode": "automatic"}),
    ("router_guidance_flow", ["-"], {"routing_hint": ""}),
    ("router_decision_flow", ["9", "1"], {"decision_route": {"provider_id": "p", "model_id": "m"}, "decision_kind": "model"}),
    ("router_decision_flow", ["0"], {"decision_route": None, "decision_kind": "model"}),
])
async def test_router_settings_flows_save_choices_and_reload(monkeypatch, flow, answers, expected):
    """Exercise Telegram input flows with invalid choices and helper reset"""
    providers = Mock()
    providers.list_providers.return_value = [SimpleNamespace(enabled=True, descriptor=SimpleNamespace(id="p", name="P", capabilities=SimpleNamespace(composite=False)), models=[SimpleNamespace(model_id="m")])]
    providers.get_provider.return_value = SimpleNamespace(descriptor=SimpleNamespace(name="P"), models=[SimpleNamespace(model_id="m", display_name="M")])
    services = SimpleNamespace(providers=providers, runtime=SimpleNamespace(invalidate_model=Mock()))
    monkeypatch.setattr(routers_menu, "ask_value", AsyncMock(side_effect=answers))
    detail = AsyncMock()
    monkeypatch.setattr(routers_menu, "show_router_detail", detail)
    await getattr(routers_menu, flow)(cb=object(), router_id="r", services=services, bridge=Mock(), state=Mock(), localization=SimpleNamespace(t=lambda *, key: key))
    commands = [call.kwargs["command"] for call in providers.execute.call_args_list]
    assert commands[0].action == "router_settings"
    assert commands[0].values == expected
    assert commands[1].action == "reload"
    detail.assert_awaited_once()


async def test_jev_selection_uses_existing_key(monkeypatch):
    """Allow Telegram to select Jev without receiving the secret"""
    providers = Mock()
    providers.list_providers.return_value = []
    providers.routers.return_value = [{"id": "r", "has_jev_api_key": True}]
    services = SimpleNamespace(providers=providers, runtime=SimpleNamespace(invalidate_model=Mock()))
    monkeypatch.setattr(routers_menu, "ask_value", AsyncMock(return_value="1"))
    monkeypatch.setattr(routers_menu, "show_router_detail", AsyncMock())
    await routers_menu.router_decision_flow(cb=object(), router_id="r", services=services, bridge=Mock(), state=Mock(), localization=SimpleNamespace(t=lambda *, key: key))
    assert providers.execute.call_args_list[0].kwargs["command"].values == {"decision_kind": "jev"}


async def test_automatic_router_detail_escapes_guidance_and_exposes_controls():
    """Render decision-model and guidance controls with safe HTML text"""
    providers = Mock()
    providers.routers.return_value = [{"id": "r", "name": "R", "routes": [], "mode": "automatic", "decision_route": None, "routing_hint": "<guidance>", "timeout_seconds": None}]
    providers.execute.return_value = 0
    bridge = SimpleNamespace(edit_inline_message=AsyncMock())
    await routers_menu.show_router_detail(cb=object(), router_id="r", services=SimpleNamespace(providers=providers), bridge=bridge, state=Mock(), localization=SimpleNamespace(t=lambda *, key, **kwargs: key))
    sent = bridge.edit_inline_message.call_args.kwargs
    assert "&lt;guidance&gt;" in sent["text"]
    callbacks = [button.callback_data for row in sent["reply_markup"].inline_keyboard for button in row]
    assert "rtrdecision:r" in callbacks
    assert "rtrhint:r" in callbacks
