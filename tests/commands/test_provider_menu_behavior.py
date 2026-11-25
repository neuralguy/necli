import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.cli.commands.menus import api
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.shared.localization import Localization


def provider_view(*, provider_id, oauth=False):
    """Build provider metadata for real menu navigation"""
    auth_kind = "api_key"

    if oauth:
        auth_kind = "oauth"

    return SimpleNamespace(
        descriptor=SimpleNamespace(
            id=provider_id, name=provider_id,
            capabilities=SimpleNamespace(auth_kind=auth_kind, usage_reporting=oauth),
        ),
        models=(SimpleNamespace(model_id="model-id"),),
        authenticated=True,
        base_url=f"https://{provider_id}.invalid/v1",
    )


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("width", [24, 48, 100])
def test_provider_search_selects_original_provider(bound_ui_settings, monkeypatch, language, width):
    """Search full URLs and return the original provider index in the catalog"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    monkeypatch.setattr(target=bound_ui_settings._general, name="get", value=lambda *, key, default=None: {"language": language}.get(key, default))
    providers = [provider_view(provider_id=f"P{index:02}") for index in range(15)]
    services = SimpleNamespace(providers=SimpleNamespace(usage=lambda **kwargs: SimpleNamespace(values={}), credentials=lambda **kwargs: []))
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))

    async def run_overlay(*, overlay):
        """Filter by a provider endpoint and confirm the mapped selection"""
        overlay.shell = shell
        assert overlay.catalog
        assert overlay.restore_input_to_bottom
        assert tuple(overlay.column_headers) == (ui.localization.t(key="api.col_keys"), ui.localization.t(key="api.col_models"), ui.localization.t(key="api.col_balance"))
        assert overlay.items[0]["cols"] == ["0", "1", "—"]
        overlay.on_text_changed(text="P12.invalid/v1")
        screen = strip_ansi(s=overlay.render(width=width))
        assert "P12" in screen
        assert [item["label"] for item in overlay.items] == ["P12"]
        overlay.on_text_changed(text="")
        overlay.selected = len(overlay.items) - 2
        overlay.handle_key(key="down", event=None)
        assert overlay._original_index() == len(providers) + 2
        assert overlay.items[overlay.selected]["label"] == ui.localization.t(key="api.add_provider")
        overlay.on_text_changed(text="P12.invalid/v1")
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell.run_overlay = run_overlay
    result = asyncio.run(main=api._provider_menu(providers=providers, active_api="", services=services, shell=shell, ui=ui))
    assert result == 12


@pytest.mark.parametrize("count", [0, 3])
@pytest.mark.parametrize("selected, expected", [(1, -1), (2, 0)])
def test_provider_connection_actions_follow_the_complete_list(bound_ui_settings, count, selected, expected):
    """Keep connection actions together and map their results with any provider count"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    providers = [provider_view(provider_id=f"Provider{index}") for index in range(count)]
    services = SimpleNamespace(providers=SimpleNamespace(usage=lambda **kwargs: SimpleNamespace(values={}), credentials=lambda **kwargs: []))

    async def run_overlay(*, overlay):
        """Choose one of the real connection actions"""
        assert [item["label"] for item in overlay.items[:count]] == [provider.descriptor.name for provider in providers]
        assert overlay.items[count] == {"separator": True}
        assert [item["label"] for item in overlay.items[count + 1:]] == [ui.localization.t(key="api.chatgpt_connect"), ui.localization.t(key="api.add_provider")]
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.selected = count + selected
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    result = asyncio.run(main=api._provider_menu(providers=providers, active_api="", services=services, shell=SimpleNamespace(run_overlay=run_overlay), ui=ui))

    if expected == 0:
        expected = count

    assert result == expected


@pytest.mark.parametrize("cancel", [False, True])
def test_live_usage_refresh_preserves_search_and_unsubscribes(bound_ui_settings, cancel):
    """Refresh the actual shell cache without losing search and release listeners"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    provider = provider_view(provider_id="Account", oauth=True)
    unsubscribe = Mock()

    def subscribe(*, provider_id, listener):
        """Capture the account listener and expose its cleanup"""
        service.listener = listener
        assert provider_id == "Account"
        return unsubscribe

    service = SimpleNamespace(
        usage=lambda **kwargs: SimpleNamespace(values={}),
        credentials=lambda **kwargs: [],
        subscribe_usage=subscribe,
        schedule_usage_refresh=Mock(),
    )
    shell = SimpleNamespace(
        overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="Account", cursor_position=7),
        invalidate=Mock(),
    )
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: 120, overlay_budget=lambda: 18)

    async def run_overlay(*, overlay):
        """Render cached account data before and after a subscription event"""
        overlay.shell = shell
        owner.overlay = overlay
        overlay.on_text_changed(text="Account")
        before = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        assert "Account" in before
        version = overlay.version()
        service.listener(SimpleNamespace(provider_id="Account", values={
            "five_hour_remaining_percent": 75,
            "five_hour_reset_after_seconds": 3600,
            "remaining_percent": 90,
            "reset_after_seconds": 86400,
        }))
        after = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        assert overlay.version() != version
        assert "75%-1:00h|90%-1:00:00d" in after
        assert overlay.text == "Account"
        assert overlay._original_index() == 0

        if cancel:
            raise asyncio.CancelledError

        return 0

    shell.run_overlay = run_overlay
    pending = api._provider_menu(providers=[provider], active_api="Account", services=SimpleNamespace(providers=service), shell=shell, ui=ui)

    if cancel:
        with pytest.raises(expected_exception=asyncio.CancelledError):
            asyncio.run(main=pending)
    else:
        assert asyncio.run(main=pending) == 0

    unsubscribe.assert_called_once_with()
    shell.invalidate.assert_called_once_with()
    service.schedule_usage_refresh.assert_called_once_with(provider_id="Account")


def test_model_management_actions_cannot_be_marked_for_deletion(bound_ui_settings):
    """Mark models while keeping add and delete actions out of model indices"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    provider = provider_view(provider_id="Provider")
    provider.models = (SimpleNamespace(model_id="model-id", display_name="Model", input_price=1, output_price=2, context_window=100000),)
    services = SimpleNamespace(providers=SimpleNamespace(get_provider=lambda **kwargs: provider))
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))

    async def run_overlay(overlay):
        """Toggle the actual model and attempt to toggle both management actions"""
        overlay.shell = shell
        assert overlay.framed
        assert "Model" in strip_ansi(s=overlay.render(width=100))
        overlay.handle_key(key="space", event=None)
        overlay.handle_key(key="down", event=None)
        overlay.handle_key(key="space", event=None)
        overlay.handle_key(key="down", event=None)
        overlay.handle_key(key="space", event=None)
        assert overlay.checked == {0}
        return None

    shell.run_overlay = run_overlay
    asyncio.run(main=api._api_models_menu(provider_id="Provider", services=services, shell=shell, ui=ui))


def test_oauth_account_opens_without_waiting_for_usage_refresh(monkeypatch):
    """Open account settings directly even when forced usage refresh would fail"""
    provider = provider_view(provider_id="Account", oauth=True)
    provider.can_refresh_authenticated_usage = True
    service = SimpleNamespace(
        list_providers=lambda: [provider],
        refresh_usage=AsyncMock(side_effect=RuntimeError("usage unavailable")),
    )
    selected = api.SlashResult(switch_api="Account", switch_api_model="model-id")
    detail = AsyncMock(return_value=selected)
    monkeypatch.setattr(target=api, name="_provider_menu", value=AsyncMock(return_value=0))
    monkeypatch.setattr(target=api, name="_api_provider_detail", value=detail)
    shell = object()
    ui = object()
    services = SimpleNamespace(providers=service, settings=SimpleNamespace(get=lambda **kwargs: "Account"))
    result = asyncio.run(main=api.api_interactive(services=services, shell=shell, ui=ui))
    assert result is selected
    detail.assert_awaited_once_with(provider=provider, active_api="Account", services=services, shell=shell, ui=ui)
    service.refresh_usage.assert_not_awaited()
