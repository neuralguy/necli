import asyncio
from types import SimpleNamespace

import pytest

from necli.bootstrap import settings_menu
from necli.interfaces.cli.commands.definitions.interactive import settings
from necli.interfaces.cli.commands.menus import settings as menu


def test_bound_settings_action_receives_exact_run_dependencies(monkeypatch):
    calls = []

    async def handler(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(settings_menu, "settings_interactive", handler)
    deps = {key: object() for key in ("services", "ui", "shell", "user_prompts", "notifications", "open_insights")}
    action = settings_menu.bind_settings_menu(**deps)
    asyncio.run(action(action="prompts"))
    assert calls == [{**deps, "action": "prompts"}]


def test_bound_statusline_action_receives_only_settings_and_presentation_dependencies(monkeypatch):
    """Open the fictional preview without accessing the current session"""
    calls = []

    async def handler(**kwargs):
        """Record the dependencies passed to the status-line menu"""
        calls.append(kwargs)

    monkeypatch.setattr(target=menu, name="statusline_interactive", value=handler)
    deps = {key: object() for key in (
        "services", "ui", "shell", "user_prompts", "notifications", "open_insights",
    )}
    action = settings_menu.bind_settings_menu(**deps)
    asyncio.run(main=action(action="statusline"))
    assert calls == [{key: deps[key] for key in ("services", "ui", "shell")}]


def test_settings_slash_awaits_bound_action_and_rejects_missing_binding():
    calls = []

    async def open_menu(*, action):
        calls.append(action)

    asyncio.run(settings(context=SimpleNamespace(settings_action=open_menu, command_name="/prompts")))
    assert calls == ["prompts"]
    with pytest.raises(RuntimeError, match="not composed"):
        asyncio.run(settings(SimpleNamespace(settings_action=None)))


@pytest.mark.parametrize("action,target", [("lsp", "lsp_interactive"), ("mcp", "mcp_interactive"), ("display_blocks", "full_blocks_interactive")])
def test_settings_routes_to_requested_menu_with_dependencies(monkeypatch, action, target):
    calls = []

    async def handler(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(menu, target, handler)
    services = SimpleNamespace(integrations=object())
    ui, shell = object(), object()
    asyncio.run(menu.settings_interactive(action=action, services=services, ui=ui, shell=shell, user_prompts=object(), notifications=object(), open_insights=None))
    assert calls == [{("service" if action in ("lsp", "mcp") else "services"): services.integrations if action in ("lsp", "mcp") else services, "ui": ui, "shell": shell}]


def test_settings_insights_uses_supplied_callback():
    calls = []

    async def insights():
        calls.append(True)

    asyncio.run(menu.settings_interactive(action="insights_reports", services=object(), ui=object(), shell=object(), user_prompts=object(), notifications=object(), open_insights=insights))
    assert calls == [True]
