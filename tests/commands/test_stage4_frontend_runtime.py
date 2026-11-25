import asyncio
from types import SimpleNamespace

import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCommand,
    ProviderTemplate,
    ProviderView,
)
from necli.infrastructure import configuration as config
from necli.infrastructure.configuration.paths import resource_path
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.persistence import settings_store as settings
from necli.infrastructure.providers.config import ApiConfiguration
from necli.interfaces.cli.commands import onboarding
from necli.interfaces.cli.commands.menus import api
from necli.interfaces.cli.ui import menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.headless import bootstrap as headless_bootstrap
from necli.interfaces.shared.localization import Localization


@pytest.fixture
def provider_service(monkeypatch, tmp_path):
    """Isolate the composed service from provider files and frontend settings"""
    monkeypatch.setattr(settings, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "_config_cache", None)
    monkeypatch.setattr(settings, "_config_load_failed", False)
    return create_provider_services(
        configuration=ApiConfiguration(file=tmp_path / "apis.json"),
        settings=SettingsAdapter(),
        definitions_directory=resource_path("apis", "definitions"),
    ).providers


@pytest.mark.parametrize("family", ["openai", "anthropic"])
def test_custom_provider_format_selection(provider_service, monkeypatch, family):
    """Create each compatible family through the actual CLI format selector"""
    answers = iter(["Custom Endpoint", "https://custom.invalid/v1"])
    captured = []
    templates = [item for item in provider_service.templates() if item.format_label_key]

    async def ask_text(**kwargs):
        """Supply custom provider name and URL"""
        return next(answers)

    async def choose(**kwargs):
        """Capture the format rows and choose the requested family"""
        captured.append(kwargs)
        return next(
            index for index, template in enumerate(templates) if template.api_format == family
        )

    monkeypatch.setattr(api.overlays, "ask_text", ask_text)
    monkeypatch.setattr(api, "card_menu", choose)
    asyncio.run(
        main=api._api_add_menu(
            services=SimpleNamespace(providers=provider_service), shell=object(), ui=object()
        )
    )
    view = provider_service.get_provider(provider_id="custom_endpoint")

    assert len(captured[0]["items"]) == 2
    assert {template.api_format for template in templates} == {"openai", "anthropic"}
    assert all(isinstance(template, ProviderTemplate) for template in templates)
    assert all(template.capabilities.auth_kind == "api_key" for template in templates)
    assert isinstance(view, ProviderView)
    assert view.descriptor.name == "Custom Endpoint"
    assert view.descriptor.capabilities.auth_kind == "api_key"
    assert view.base_url == "https://custom.invalid/v1"
    assert view.configuration["api_format"] == family

    if family == "openai":
        assert view.configuration["type"] == "openai_compatible"
    else:
        assert view.configuration["type"] == "anthropic"

    assert provider_service.get_provider(provider_id="custom_endpoint") == view


def test_custom_provider_cancel(provider_service, monkeypatch, tmp_path):
    """Cancel the actual format picker without persisting a provider"""
    prompts = []

    async def ask_text(**kwargs):
        """Record the only input requested before cancellation"""
        prompts.append(kwargs)
        return "Cancelled Provider"

    async def choose(**kwargs):
        """Close the format selector without a selection"""
        assert len(kwargs["items"]) == 2
        return None

    monkeypatch.setattr(api.overlays, "ask_text", ask_text)
    monkeypatch.setattr(api, "card_menu", choose)
    asyncio.run(
        main=api._api_add_menu(
            services=SimpleNamespace(providers=provider_service), shell=object(), ui=object()
        )
    )

    assert len(prompts) == 1
    assert provider_service.list_providers() == ()
    assert not (tmp_path / "apis.json").exists()


@pytest.mark.parametrize("choice", [None, 8])
def test_onboarding_catalog_without_placeholder_on_skip_or_cancel(provider_service, monkeypatch, choice):
    """Preserve provider templates and create a fallback on skip or cancel"""
    captured = []

    async def choose(**kwargs):
        """Capture the rendered onboarding choices before skipping setup"""
        captured.append(kwargs)
        return choice

    monkeypatch.setattr(onboarding, "_show_hero", lambda **kwargs: None)
    ui = SimpleNamespace(select_menu=choose)
    assert asyncio.run(main=onboarding._step_provider(providers=provider_service, settings=SettingsAdapter(), ui=ui)) == (False, 0 if choice is None else 8)
    templates = sorted(
        [item for item in provider_service.templates() if item.onboarding_order is not None],
        key=lambda item: item.onboarding_order,
    )

    assert [item.id for item in templates] == [
        "chatgpt",
        "openai",
        "anthropic",
        "google",
        "openrouter",
        "groq",
        "xai",
        "ollama",
    ]
    assert [item["label"] for item in captured[0]["items"][:8]] == [item.name for item in templates]
    assert len(captured[0]["items"]) == 9
    assert provider_service.get_provider(provider_id="openai") is not None
    assert len(provider_service.list_providers()) == 1
    assert config.get_active_api() == ""


def test_onboarding_existing_default_activation(provider_service):
    """Activate an existing default provider only when a usable model is configured"""
    provider_service.execute(
        command=ProviderCommand(
            provider_id="openai", action="template_create", values={"template_id": "openai"}
        )
    )
    provider_service.execute(
        command=ProviderCommand(
            provider_id="openai",
            action="model_add",
            values={"model_id": "configured-model", "display_name": "Configured Model"},
        )
    )
    before = provider_service.get_provider(provider_id="openai")
    onboarding._ensure_default_provider(providers=provider_service, settings=SettingsAdapter())

    assert config.get_active_api() == "openai"
    assert config.get_active_api_model() == "configured-model"
    assert provider_service.get_provider(provider_id="openai") == before


def test_onboarding_back_does_not_create_provider(provider_service, monkeypatch):
    """Navigate backward without creating the default provider"""

    async def choose(**kwargs):
        """Return the onboarding backward-navigation sentinel"""
        return -2

    monkeypatch.setattr(onboarding, "_show_hero", lambda **kwargs: None)
    ui = SimpleNamespace(select_menu=choose)

    assert asyncio.run(
        main=onboarding._step_provider(
            start=1, providers=provider_service, settings=SettingsAdapter(), ui=ui
        )
    ) == (True, 0)
    assert provider_service.list_providers() == ()
    assert config.get_active_api() == ""


@pytest.mark.parametrize("selected", [None, 0])
def test_model_picker_uses_real_model_ids(provider_service, monkeypatch, selected, bound_ui_settings):
    """Render and select a persisted neutral model without an id alias"""
    provider_service.execute(
        command=ProviderCommand(
            provider_id="sample", action="template_create", values={"template_id": "compatible"}
        )
    )
    provider_service.execute(
        command=ProviderCommand(
            provider_id="sample",
            action="model_add",
            values={
                "model_id": "native-model",
                "display_name": "Friendly Model",
                "context_window": 64000,
            },
        )
    )
    model = provider_service.get_provider(provider_id="sample").models[0]
    rendered = []

    async def choose(**kwargs):
        """Render the real model panel and return its selected row"""
        rendered.append(kwargs["render_fn"](kwargs["initial_selected"]))
        assert kwargs["initial_selected"] == 0
        return selected

    monkeypatch.setattr(menu, "_run_panel", choose)
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: 100)
    monkeypatch.setattr(menu, "overlay_rows", lambda **kwargs: 20)
    ui_settings = bound_ui_settings
    ui = UiDependencies(
        settings=ui_settings,
        localization=Localization(settings=ui_settings),
        display=SimpleNamespace(),
    )
    result = asyncio.run(
        main=menu.select_api_model_menu(
            api_models=[model],
            current_id="native-model",
            group_labels=["Sample"],
            shell=SimpleNamespace(),
            ui=ui,
        )
    )

    assert isinstance(model, ModelConfigurationView)
    assert "Friendly Model" in rendered[0]
    assert "native-model" in rendered[0]
    assert result == selected


def test_headless_display_name_override(provider_service):
    """Resolve configured display names and retain explicit unknown model IDs"""
    provider_service.execute(
        command=ProviderCommand(
            provider_id="sample", action="template_create", values={"template_id": "compatible"}
        )
    )
    provider_service.execute(
        command=ProviderCommand(
            provider_id="sample",
            action="model_add",
            values={"model_id": "native-model", "display_name": "Friendly Model"},
        )
    )

    assert (
        headless_bootstrap.resolve_api_model_override(
            providers=provider_service, provider_id="sample", model_arg=" Friendly Model "
        )
        == "native-model"
    )
    assert (
        headless_bootstrap.resolve_api_model_override(
            providers=provider_service, provider_id="sample", model_arg="native-model"
        )
        == "native-model"
    )
    assert (
        headless_bootstrap.resolve_api_model_override(
            providers=provider_service, provider_id="sample", model_arg=" unknown-model "
        )
        == "unknown-model"
    )
    assert (
        headless_bootstrap.resolve_api_model_override(
            providers=provider_service, provider_id="missing", model_arg=" explicit-model "
        )
        == "explicit-model"
    )
