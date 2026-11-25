from __future__ import annotations

from dataclasses import replace

import pytest

from necli.application.model_routes import ModelRoute
from necli.application.providers.service import ProviderService
from necli.bootstrap.model_routes import create_model_route_resolver
from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderDescriptor,
    ProviderView,
)


class MemorySettings:
    """Hold only this test's route settings in memory."""

    def __init__(self, **values):
        self.values = dict(values)

    def get(self, *, key, default=None):
        """Read a configured value or its default."""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Persist an updated value in the same isolated settings object."""
        self.values[key] = value


class MemoryProviderAdmin:
    """Expose neutral provider views without global registry state."""

    def __init__(self, *providers):
        self.providers = {provider.descriptor.id: provider for provider in providers}

    def get_provider(self, *, provider_id):
        """Find a provider or report that it is unavailable."""
        return self.providers.get(provider_id)


def _provider(*, enabled=True):
    """Construct one canonical provider view containing one helper model."""
    model = ModelConfigurationView(
        provider_id="helperprov",
        model_id="helpermodel",
        display_name="Helper Model",
        context_window=100,
        input_price=0.0,
        output_price=0.0,
    )
    return ProviderView(
        descriptor=ProviderDescriptor(id="helperprov", name="Helper Provider"),
        enabled=enabled,
        base_url="https://helper.invalid/v1",
        models=(model,),
        default_model="helpermodel",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )


@pytest.fixture
def route_env():
    """Give each test an isolated resolver, settings, and provider collection."""
    settings = MemorySettings()
    admin = MemoryProviderAdmin(_provider())
    routes = create_model_route_resolver(settings=settings, providers=ProviderService(admin=admin))
    return routes, settings, admin


@pytest.fixture
def helper_route(route_env):
    """Configure helper and image routes through the injected settings contract."""
    routes, settings, _ = route_env
    settings.values.update(
        {
            "helper_provider": "helperprov",
            "helper_model": "helpermodel",
            "image_provider": "helperprov",
            "image_model": "helpermodel",
            "image_model_mode": "all",
            "helper_compress": True,
            "helper_poke": False,
        }
    )
    return routes, settings


def test_configured_route_returns_configured_pair(helper_route):
    """Resolve an existing provider/model pair."""
    routes, _ = helper_route
    assert routes.configured_route(kind="helper") == ModelRoute("helperprov", "helpermodel")


def test_configured_route_none_without_config(route_env):
    """Report no route when settings are empty."""
    routes, _, _ = route_env
    assert routes.configured_route(kind="helper") is None


def test_effective_route_falls_back_to_main(route_env):
    """Fall back to the main route when no helper is configured."""
    routes, _, _ = route_env
    assert routes.effective_route(
        kind="helper", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("mainp", "mainm")


def test_effective_action_route_uses_helper_when_enabled(helper_route):
    """Use the helper selection for an enabled action."""
    routes, _ = helper_route
    assert routes.effective_action_route(
        action="compress", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("helperprov", "helpermodel")


def test_effective_action_route_main_when_disabled(helper_route):
    """Keep the primary route when the action is disabled."""
    routes, _ = helper_route
    assert routes.effective_action_route(
        action="poke", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("mainp", "mainm")


def test_image_mode_reports_all(helper_route):
    """Read the image policy from injected settings."""
    routes, _ = helper_route
    assert routes.image_mode() == "all"
    assert routes.configured_route(kind="image") == ModelRoute("helperprov", "helpermodel")


def test_route_label_renders_definition_and_model(helper_route):
    """Format the neutral provider/model display names."""
    routes, _ = helper_route
    assert routes.route_label(kind="helper") == "Helper Provider / Helper Model"


def test_configured_route_rejects_disabled_definition(helper_route, route_env):
    """Never send requests to a disabled provider."""
    routes, _ = helper_route
    _, _, admin = route_env
    admin.providers["helperprov"] = replace(_provider(), enabled=False)
    assert routes.configured_route(kind="helper") is None


def test_configured_route_rejects_unknown_model(helper_route):
    """Reject a model not exposed by the configured provider."""
    routes, settings = helper_route
    settings.set_value(key="helper_model", value="unknown-model")
    assert routes.configured_route(kind="helper") is None


def test_set_and_clear_route_persist(route_env):
    """Write and clear both route keys through the settings port."""
    routes, settings, _ = route_env
    routes.set_route(kind="helper", provider_id="p", model_id="m")
    assert settings.values == {"helper_provider": "p", "helper_model": "m"}
    routes.clear_route(kind="helper")
    assert settings.values == {"helper_provider": "", "helper_model": ""}


def test_resolvers_do_not_leak_configuration(route_env):
    """Show that two resolvers have no shared mutable settings state."""
    first, settings, _ = route_env
    second = create_model_route_resolver(
        settings=MemorySettings(), providers=ProviderService(admin=MemoryProviderAdmin(_provider()))
    )
    first.set_route(kind="helper", provider_id="helperprov", model_id="helpermodel")
    assert first.configured_route(kind="helper") == ModelRoute("helperprov", "helpermodel")
    assert second.configured_route(kind="helper") is None
    assert settings.values["helper_model"] == "helpermodel"
