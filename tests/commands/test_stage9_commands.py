import asyncio
from types import SimpleNamespace

from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderView,
)
from necli.interfaces.cli.commands.definitions import interactive
from necli.interfaces.cli.commands.definitions.contracts import SlashResult


def test_model_menu_orders_active_provider_and_releases_usage_subscription(monkeypatch) -> None:
    """Verify current-provider priority, disabled-provider inclusion, and usage cleanup"""
    model = ModelConfigurationView(
        provider_id="active",
        model_id="model",
        display_name="Model",
        context_window=100,
        input_price=0,
        output_price=0,
    )
    active = ProviderView(
        descriptor=ProviderDescriptor(
            id="active", name="Active", capabilities=ProviderCapabilities(usage_reporting=True)
        ),
        enabled=False,
        base_url="",
        models=(model,),
        default_model="model",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="",
    )
    other = ProviderView(
        descriptor=ProviderDescriptor(id="other", name="Other"),
        enabled=True,
        base_url="",
        models=(),
        default_model="",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=False,
        status="",
    )
    unsubscribed = []
    captured = {}

    class Service:
        """Supply provider metadata and usage for model selection"""

        def list_providers(self):
            """Return providers in storage order"""
            return (other, active)

        def usage(self, *, provider_id):
            """Return one provider usage snapshot"""
            return SimpleNamespace(values={})

        def subscribe_usage(self, *, provider_id, listener):
            """Record the usage subscription release"""
            return lambda: unsubscribed.append(provider_id)

        def schedule_usage_refresh(self, *, provider_id):
            """Record the selected provider refresh"""
            captured["scheduled"] = provider_id

    async def select_api_model_menu(**kwargs):
        """Capture model selector metadata without selecting a row"""
        captured.update(kwargs)
        return None

    services = SimpleNamespace(
        providers=Service(),
        settings=SimpleNamespace(
            get=lambda *, key, default=None: {
                "active_api": "active",
                "active_api_model": "model",
            }.get(key, default)
        ),
    )
    shell = SimpleNamespace(
        ui=SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kwargs: key))
    )
    monkeypatch.setattr(interactive, "select_api_model_menu", select_api_model_menu)

    assert (
        asyncio.run(
            interactive._run_model_menu(result=SlashResult(), services=services, shell=shell)
        )
        == SlashResult()
    )
    assert captured["api_models"][0] == model
    assert captured["action_indices"] == (1, 2)
    assert captured["scheduled"] == "active"
    assert unsubscribed == ["active"]
