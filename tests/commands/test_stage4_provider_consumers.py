from __future__ import annotations

from types import SimpleNamespace


def test_helper_and_mentor_model_lists_use_provider_views(monkeypatch) -> None:
    """Verify helper and mentor menus use neutral provider model metadata"""
    from necli.core.models.providers import (
        ModelConfigurationView,
        ProviderCapabilities,
        ProviderDescriptor,
        ProviderView,
        UsageSnapshot,
    )
    from necli.interfaces.cli.commands import mentor
    from necli.interfaces.cli.commands.menus import helpers

    model = ModelConfigurationView(
        provider_id="provider-a",
        model_id="model-a",
        display_name="Model A",
        context_window=4096,
        input_price=0,
        output_price=0,
    )
    provider = ProviderView(
        descriptor=ProviderDescriptor(
            id="provider-a",
            name="Provider A",
            capabilities=ProviderCapabilities(usage_reporting=True),
        ),
        enabled=True,
        base_url="https://provider.invalid",
        models=(model,),
        default_model="model-a",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )
    service = SimpleNamespace(
        list_providers=lambda: (provider,),
        get_provider=lambda *, provider_id: provider,
        usage=lambda *, provider_id: UsageSnapshot(
            provider_id=provider_id,
            values={"remaining_percent": 80, "five_hour_remaining_percent": 90},
        ),
    )
    settings = SimpleNamespace(
        get=lambda *, key, default=None: "provider-a" if key == "active_api" else default
    )
    services = SimpleNamespace(providers=service, settings=settings)
    ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: " · "))
    helper_models, helper_providers, helper_labels = helpers._available_models(services=services, ui=ui)
    mentor_models, mentor_providers, mentor_labels = mentor._available_models(services=services, ui=ui)

    assert helper_models == [model]
    assert helper_providers == ["provider-a"]
    assert helper_labels[0].startswith("Provider A · ")
    assert mentor_models == [model]
    assert mentor_providers == ["provider-a"]
    assert mentor_labels == helper_labels


def test_router_routes_use_provider_views(monkeypatch) -> None:
    """Verify router membership uses neutral views and excludes composite providers"""
    from necli.core.models.providers import (
        ModelConfigurationView,
        ProviderCapabilities,
        ProviderDescriptor,
        ProviderView,
    )
    from necli.interfaces.cli.commands.menus import routers

    model = ModelConfigurationView(
        provider_id="provider-a",
        model_id="model-a",
        display_name="Model A",
        context_window=4096,
        input_price=0,
        output_price=0,
    )
    provider = ProviderView(
        descriptor=ProviderDescriptor(id="provider-a", name="Provider A"),
        enabled=True,
        base_url="https://provider.invalid",
        models=(model,),
        default_model="model-a",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )
    composite = ProviderView(
        descriptor=ProviderDescriptor(
            id="composite",
            name="Composite",
            capabilities=ProviderCapabilities(composite=True),
        ),
        enabled=True,
        base_url="",
        models=(model,),
        default_model="model-a",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )
    services = SimpleNamespace(
        providers=SimpleNamespace(list_providers=lambda: (provider, composite))
    )
    routes = routers._available_routes(services=services)

    assert routes == [({"provider_id": "provider-a", "model_id": "model-a"}, model, "Provider A")]
