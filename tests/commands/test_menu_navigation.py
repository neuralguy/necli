import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.interfaces.cli.commands.menus import api, display, settings
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


def test_nested_display_menu_restores_each_level_and_resets_on_reopen(bound_ui_settings):
    """Navigate real card overlays through cancellation at two nested levels"""
    ui = Mock(spec=UiDependencies)
    ui.localization = SimpleNamespace(t=lambda *, key: key)
    ui.settings = bound_ui_settings
    ui.display = Mock()
    ui.display.get_full_blocks.return_value = set()
    services = SimpleNamespace(settings=bound_ui_settings, tools=SimpleNamespace(list_tools=lambda: [{"name": "read"}]))
    selected = []
    keys = iter([("down", "down", "enter"), ("down", "enter"), ("escape",), ("escape",), ("escape",), ("escape",)])

    async def run_overlay(overlay):
        """Apply keyboard input to the real overlay and capture its starting cursor"""
        assert isinstance(overlay, CardMenu)
        selected.append((overlay.card_title, overlay.selected))
        overlay.future = asyncio.get_running_loop().create_future()

        for key in next(keys):
            overlay.handle_key(key=key, event=None)

        return await overlay.future

    shell = SimpleNamespace(run_overlay=run_overlay)

    async def navigate():
        """Open nested block settings and then reopen the top-level command"""
        await settings.settings_interactive(
            action="ui", services=services, ui=ui, shell=shell,
            user_prompts=Mock(), notifications=Mock(), open_insights=Mock(),
        )
        await display.full_blocks_interactive(services=services, ui=ui, shell=shell)

    asyncio.run(main=navigate())
    assert selected == [
        ("ui.title", 0), ("display.title", 0), ("display.full", 0),
        ("display.title", 1), ("ui.title", 2), ("display.title", 0),
    ]


@pytest.mark.parametrize("current, expected", [(None, 2), (-1, 0), (2, 3), (3, 4)])
def test_provider_selector_restores_provider_and_action_rows(monkeypatch, bound_ui_settings, current, expected):
    """Restore provider indices including separate OAuth account rows"""
    providers = [
        SimpleNamespace(descriptor=SimpleNamespace(
            id="oauth", name="OAuth", capabilities=SimpleNamespace(auth_kind="oauth", usage_reporting=True),
        ), models=(), authenticated=False, base_url="https://subscription.invalid"),
    ]

    for name in ("first", "second"):
        providers.append(SimpleNamespace(
            descriptor=SimpleNamespace(id=name, name=name, capabilities=SimpleNamespace(auth_kind="api_key", usage_reporting=False)),
            models=(), authenticated=True, base_url="https://example.invalid",
        ))

    services = SimpleNamespace(providers=SimpleNamespace(usage=lambda **kwargs: SimpleNamespace(values={})))
    ui = Mock(spec=UiDependencies)
    ui.localization = Localization(settings=SimpleNamespace(get=lambda *, key, default=None: default))
    positions = []

    async def run_panel(**kwargs):
        """Capture the initial selection without rendering terminal output"""
        positions.append(kwargs["initial_selected"])
        return None

    monkeypatch.setattr(target=api, name="_run_panel", value=run_panel)
    asyncio.run(main=api._provider_menu(
        providers=providers, active_api="first", current=current, services=services,
        shell=Mock(), ui=ui,
    ))
    assert positions == [expected]
