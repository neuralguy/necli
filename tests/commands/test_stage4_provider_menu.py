import asyncio
from types import SimpleNamespace

from necli.core.models.providers import ModelConfigurationView
from necli.interfaces.cli.commands.menus import api
from necli.interfaces.cli.ui import menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


def test_provider_rows_use_neutral_usage_and_provider_view(monkeypatch):
    """Build provider selector rows using provider views and usage snapshots"""
    provider = SimpleNamespace(
        descriptor=SimpleNamespace(
            id="provider",
            name="Provider",
            capabilities=SimpleNamespace(auth_kind="api_key", usage_reporting=False),
        ),
        models=(object(),),
        authenticated=True,
        base_url="https://provider.invalid/v1",
    )
    usage = SimpleNamespace(values={"balance": 12.5})
    services = SimpleNamespace(providers=SimpleNamespace(usage=lambda **kwargs: usage))

    rows = api._provider_rows(providers=[provider], active_api="provider", services=services)

    assert rows[0]["label"] == "Provider"
    assert rows[0]["balance"] == "12.5$"
    assert rows[0]["badge_style"] == "success"


def test_provider_menu_includes_oauth_accounts_in_provider_rows(monkeypatch, bound_ui_settings):
    """Show OAuth accounts alongside the persistent sign-in action"""
    oauth_provider = SimpleNamespace(
        descriptor=SimpleNamespace(
            id="oauth",
            name="Account one",
            capabilities=SimpleNamespace(auth_kind="oauth", usage_reporting=True),
        ),
        models=(),
        authenticated=False,
        base_url="https://subscription.invalid",
    )
    standard_provider = SimpleNamespace(
        descriptor=SimpleNamespace(
            id="standard",
            name="Standard",
            capabilities=SimpleNamespace(auth_kind="api_key", usage_reporting=False),
        ),
        models=(),
        authenticated=True,
        base_url="https://standard.invalid",
    )
    services = SimpleNamespace(
        providers=SimpleNamespace(usage=lambda **kwargs: SimpleNamespace(values={}))
    )
    ui = UiDependencies(
        settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=SimpleNamespace()
    )
    shell = SimpleNamespace()
    rendered = []

    async def render_menu(**kwargs):
        rendered.append(kwargs["render_fn"](kwargs["initial_selected"]))
        return None

    monkeypatch.setattr(api, "_run_panel", render_menu)
    monkeypatch.setattr(api, "render_width", lambda **kwargs: 80)
    monkeypatch.setattr(api, "overlay_rows", lambda **kwargs: 20)

    import asyncio

    result = asyncio.run(
        api._provider_menu(
            providers=[oauth_provider, standard_provider],
            active_api="",
            services=services,
            shell=shell,
            ui=ui,
        )
    )

    assert result is None
    assert "Account one" in rendered[0]
    assert "Standard" in rendered[0]


def test_format_selector_uses_unique_plugin_owned_formats(monkeypatch):
    """Exercise the real template catalog without duplicate or OAuth format rows"""
    captured = {}

    async def choose(**kwargs):
        """Capture format rows and choose the current format"""
        captured.update(kwargs)
        return kwargs["current"]

    monkeypatch.setattr(api, "card_menu", choose)
    import tempfile
    from pathlib import Path

    from necli.bootstrap.providers import create_provider_services
    from necli.infrastructure.configuration.paths import resource_path
    from necli.infrastructure.configuration.settings import SettingsAdapter
    from necli.infrastructure.providers.config import ApiConfiguration

    with tempfile.TemporaryDirectory() as home:
        providers = create_provider_services(
            configuration=ApiConfiguration(file=Path(home) / "apis.json"),
            settings=SettingsAdapter(),
            definitions_directory=resource_path("apis", "definitions"),
        ).providers
        templates = providers.templates()
    expected = [template.api_format for template in templates if template.format_label_key]
    result = asyncio.run(
        api._api_format_choice(
            current="openai",
            services=SimpleNamespace(providers=providers),
            shell=object(),
            ui=object(),
        )
    )

    assert result == "openai"
    assert set(expected) == {"openai", "anthropic"}
    assert len(captured["items"]) == 2


def test_model_picker_renders_neutral_model_identifier(monkeypatch):
    """Exercise the actual model picker with neutral management DTOs"""
    rendered = []

    async def choose(**kwargs):
        """Render the current model selection before closing the overlay"""
        rendered.append(kwargs["render_fn"](kwargs["initial_selected"]))
        return None

    monkeypatch.setattr(menu, "_run_panel", choose)
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: 100)
    monkeypatch.setattr(menu, "overlay_rows", lambda **kwargs: 20)
    model = ModelConfigurationView(
        provider_id="provider",
        model_id="model-id",
        display_name="Model Name",
        context_window=100000,
        input_price=1,
        output_price=2,
    )
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    ui = UiDependencies(
        settings=settings, localization=Localization(settings=settings), display=SimpleNamespace()
    )
    result = asyncio.run(
        menu.select_api_model_menu(
            api_models=[model],
            current_id="model-id",
            group_labels=["Provider"],
            shell=SimpleNamespace(),
            ui=ui,
        )
    )

    assert result is None
    assert "Model Name" in rendered[0]
    assert "model-id" in rendered[0]
