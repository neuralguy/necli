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
        assert tuple(overlay.column_headers) == ("Base URL", ui.localization.t(key="api.col_keys"), ui.localization.t(key="api.col_models"), ui.localization.t(key="api.col_balance"))
        assert overlay.items[0]["cols"] == ["https://P00.invalid/v1", "0", "1", "—"]
        overlay.on_text_changed(text="P12.invalid/v1")
        screen = strip_ansi(s=overlay.render(width=width))
        assert "P12" in screen

        if width == 100:
            assert "https://P12.invalid/v1" in screen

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


@pytest.mark.parametrize("provider_ids", [("routers", "Provider"), ("Provider", "routers")])
def test_api_catalog_excludes_routers_and_opens_selected_provider(bound_ui_settings, monkeypatch, provider_ids):
    """Exclude the synthetic provider before building menu indices and opening details"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    providers = tuple(provider_view(provider_id=provider_id) for provider_id in provider_ids)
    service = SimpleNamespace(
        list_providers=Mock(return_value=providers),
        usage=Mock(return_value=SimpleNamespace(values={})),
        credentials=Mock(return_value=[]),
    )
    services = SimpleNamespace(providers=service, settings=SimpleNamespace(get=lambda **kwargs: "routers"))
    selected = api.SlashResult(switch_api="Provider", switch_api_model="model-id")
    detail = AsyncMock(return_value=selected)
    monkeypatch.setattr(target=api, name="_api_provider_detail", value=detail)

    async def run_overlay(*, overlay):
        """Select the remaining provider using the real catalog mapping"""
        assert overlay.items == [
            {"label": "Provider", "search": "https://Provider.invalid/v1", "cols": ["https://Provider.invalid/v1", "0", "1", "—"], "active": False},
            {"separator": True},
            {"label": ui.localization.t(key="api.chatgpt_connect"), "search": ui.localization.t(key="api.chatgpt_connect_hint"), "action": True},
            {"icon": ui.settings.get(key="menu_icons.add"), "icon_style": "accent", "label": ui.localization.t(key="api.add_provider"), "search": ui.localization.t(key="api.add_hint"), "action": True},
        ]
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell = SimpleNamespace(run_overlay=run_overlay)
    result = asyncio.run(main=api.api_interactive(services=services, shell=shell, ui=ui))
    assert result is selected
    provider = next(provider for provider in providers if provider.descriptor.id == "Provider")
    detail.assert_awaited_once_with(provider=provider, active_api="routers", services=services, shell=shell, ui=ui)
    service.usage.assert_called_once_with(provider_id="Provider")
    service.credentials.assert_called_once_with(provider_id="Provider")


@pytest.mark.parametrize("selection", [None, 1, 2])
def test_api_catalog_keeps_connection_actions_when_only_routers_exist(bound_ui_settings, monkeypatch, selection):
    """Keep cancellation and both connection actions usable without real providers"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    service = SimpleNamespace(list_providers=lambda: (provider_view(provider_id="routers"),), execute=Mock())
    services = SimpleNamespace(providers=service, settings=SimpleNamespace(get=lambda **kwargs: "routers"))
    connect = AsyncMock()
    add = AsyncMock()
    monkeypatch.setattr(target=api, name="_connect_oauth_provider", value=connect)
    monkeypatch.setattr(target=api, name="_api_add_menu", value=add)
    selections = iter((selection, None))

    async def run_overlay(*, overlay):
        """Choose a connection action and cancel the reopened empty catalog"""
        assert overlay.items == [
            {"separator": True},
            {"label": ui.localization.t(key="api.chatgpt_connect"), "search": ui.localization.t(key="api.chatgpt_connect_hint"), "action": True},
            {"icon": ui.settings.get(key="menu_icons.add"), "icon_style": "accent", "label": ui.localization.t(key="api.add_provider"), "search": ui.localization.t(key="api.add_hint"), "action": True},
        ]
        return next(selections)

    shell = SimpleNamespace(run_overlay=run_overlay)
    result = asyncio.run(main=api.api_interactive(services=services, shell=shell, ui=ui))
    assert result == api.SlashResult()

    if selection == 1:
        connect.assert_awaited_once_with(provider_service=service, shell=shell, ui=ui)
    else:
        connect.assert_not_awaited()

    if selection == 2:
        add.assert_awaited_once_with(services=services, shell=shell, ui=ui)
        service.execute.assert_called_once_with(command=api.ProviderCommand(provider_id="", action="reload"))
    else:
        add.assert_not_awaited()
        service.execute.assert_not_called()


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
        assert overlay.items[0]["cols"] == ["https://Account.invalid/v1", "0", "1", "75%-1:00h|90%-1:00:00d"]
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


@pytest.mark.parametrize("active_api", ["Provider", "Other"])
def test_prompt_cache_toggle_reopens_active_conversation(bound_ui_settings, monkeypatch, active_api):
    """Apply caching changes to the current conversation without reopening unrelated models"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    provider = provider_view(provider_id="Provider")
    provider.prompt_cache = False
    provider.streaming = True
    provider.default_model = "model-id"
    refresh = AsyncMock()
    update = Mock(return_value=True)
    services = SimpleNamespace(
        providers=SimpleNamespace(
            get_provider=lambda **kwargs: provider,
            credentials=lambda **kwargs: [],
            usage=lambda **kwargs: SimpleNamespace(values={}),
            get_auth_flow=lambda **kwargs: SimpleNamespace(authenticated=True, details={}),
            set_prompt_cache=update,
        ),
        runtime=SimpleNamespace(refresh_active_model=refresh),
    )
    monkeypatch.setattr(target=api, name="card_menu", value=AsyncMock(side_effect=[4, None]))
    result = asyncio.run(main=api._api_provider_detail(
        provider=provider, active_api=active_api, services=services, shell=object(), ui=ui,
    ))
    assert result is None
    update.assert_called_once_with(provider_id="Provider", enabled=True)

    if active_api == "Provider":
        refresh.assert_awaited_once_with()
    else:
        refresh.assert_not_awaited()


@pytest.mark.parametrize("oauth, credential_count", [(False, 0), (False, 1), (False, 2), (True, 0)])
def test_provider_card_keeps_credentials_in_management_row(bound_ui_settings, monkeypatch, oauth, credential_count):
    """Keep key counts out of header facts while preserving OAuth identity and balance"""
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)
    provider = provider_view(provider_id="Provider", oauth=oauth)
    provider.prompt_cache = False
    provider.streaming = True
    provider.default_model = "model-id"
    services = SimpleNamespace(providers=SimpleNamespace(
        get_provider=lambda **kwargs: provider,
        credentials=lambda **kwargs: [object() for _ in range(credential_count)],
        get_auth_flow=lambda **kwargs: SimpleNamespace(authenticated=oauth, details={"email": "account@example.invalid"}),
        usage=lambda **kwargs: SimpleNamespace(values={"balance": 12.5}),
    ))
    menu = AsyncMock(return_value=None)
    monkeypatch.setattr(target=api, name="card_menu", value=menu)
    result = asyncio.run(main=api._api_provider_detail(
        provider=provider, active_api="Provider", services=services, shell=object(), ui=ui,
    ))
    assert result is None
    menu.assert_awaited_once()
    rendered = menu.await_args.kwargs

    if oauth:
        assert rendered["facts"][0] == "https://Provider.invalid/v1"
        assert "account@example.invalid" in rendered["facts"][1]
        assert rendered["items"][-1]["hint"] == "account@example.invalid"
    else:
        assert rendered["facts"] == ["https://Provider.invalid/v1", "12.5$"]
        assert rendered["items"][1]["label"] == ui.localization.t(key="api.manage_keys")

        if credential_count:
            assert rendered["items"][1]["badge"] == ui.localization.t(key="api.credential_count", n=credential_count)
        else:
            assert rendered["items"][1]["badge"] == f"API key: {ui.localization.t(key='common.not_set')}"
