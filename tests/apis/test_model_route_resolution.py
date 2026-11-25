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
    """Expose provider views without global registry state."""

    def __init__(self, *providers):
        self.providers = {provider.descriptor.id: provider for provider in providers}

    def get_provider(self, *, provider_id):
        """Find a provider or report that it is unavailable."""
        return self.providers.get(provider_id)


def _provider(*, enabled=True):
    """Construct one provider view exposing exactly one helper model."""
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
def resolver_env():
    """Give each test an isolated resolver, settings, and provider collection."""
    settings = MemorySettings()
    admin = MemoryProviderAdmin(_provider())
    resolver = create_model_route_resolver(settings=settings, providers=ProviderService(admin=admin))
    return resolver, settings, admin


@pytest.fixture
def configured_resolver(resolver_env):
    """Configure helper and image routes through the injected settings contract."""
    resolver, settings, _ = resolver_env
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
    return resolver, settings


def test_configured_route_returns_configured_provider_and_model(configured_resolver):
    """Resolve an existing provider/model pair."""
    resolver, _ = configured_resolver
    assert resolver.configured_route(kind="helper") == ModelRoute("helperprov", "helpermodel")


def test_configured_route_is_none_when_settings_are_empty(resolver_env):
    """Report no route when settings are empty."""
    resolver, _, _ = resolver_env
    assert resolver.configured_route(kind="helper") is None


def test_effective_route_falls_back_to_main_route(resolver_env):
    """Fall back to the main route when no helper is configured."""
    resolver, _, _ = resolver_env
    assert resolver.effective_route(
        kind="helper", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("mainp", "mainm")


def test_effective_action_route_uses_helper_when_action_enabled(configured_resolver):
    """Use the helper selection for an enabled action."""
    resolver, _ = configured_resolver
    assert resolver.effective_action_route(
        action="compress", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("helperprov", "helpermodel")


def test_effective_action_route_keeps_main_route_when_action_disabled(configured_resolver):
    """Keep the primary route when the action is disabled."""
    resolver, _ = configured_resolver
    assert resolver.effective_action_route(
        action="poke", main_provider="mainp", main_model="mainm"
    ) == ModelRoute("mainp", "mainm")


def test_image_route_and_mode_follow_settings(configured_resolver):
    """Resolve the image route and read the image policy from settings."""
    resolver, _ = configured_resolver
    assert resolver.image_mode() == "all"
    assert resolver.configured_route(kind="image") == ModelRoute("helperprov", "helpermodel")


def test_configured_route_rejects_disabled_provider(configured_resolver, resolver_env):
    """Never send requests to a disabled provider."""
    resolver, _ = configured_resolver
    _, _, admin = resolver_env
    admin.providers["helperprov"] = replace(_provider(), enabled=False)
    assert resolver.configured_route(kind="helper") is None


def test_configured_route_rejects_model_missing_from_provider(configured_resolver):
    """Reject a model not exposed by the configured provider."""
    resolver, settings = configured_resolver
    settings.set_value(key="helper_model", value="unknown-model")
    assert resolver.configured_route(kind="helper") is None


def test_set_route_writes_keys_and_clear_empties_them(resolver_env):
    """Write and clear both route keys through the settings port."""
    resolver, settings, _ = resolver_env
    resolver.set_route(kind="helper", provider_id="p", model_id="m")
    assert settings.values == {"helper_provider": "p", "helper_model": "m"}
    resolver.clear_route(kind="helper")
    assert settings.values == {"helper_provider": "", "helper_model": ""}


def test_resolver_instances_do_not_share_settings_state(resolver_env):
    """Keep each resolver's settings isolated from other instances."""
    first, settings, _ = resolver_env
    second = create_model_route_resolver(
        settings=MemorySettings(), providers=ProviderService(admin=MemoryProviderAdmin(_provider()))
    )
    first.set_route(kind="helper", provider_id="helperprov", model_id="helpermodel")
    assert first.configured_route(kind="helper") == ModelRoute("helperprov", "helpermodel")
    assert second.configured_route(kind="helper") is None
    assert settings.values["helper_model"] == "helpermodel"
