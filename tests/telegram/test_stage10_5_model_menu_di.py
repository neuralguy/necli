from types import SimpleNamespace

from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderView,
)
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.models_menu import _models_view


class FakeDiagnostics:
    """Supply the menu state's diagnostic port"""

    def record(self, *, event, error):
        """Accept diagnostic event data"""


def _provider(*, provider_id, model_id, display_name):
    """Build a provider view containing one model"""
    model = ModelConfigurationView(
        provider_id=provider_id,
        model_id=model_id,
        display_name=display_name,
        context_window=1000,
        input_price=0,
        output_price=0,
    )
    return ProviderView(
        descriptor=ProviderDescriptor(
            id=provider_id, name=provider_id, capabilities=ProviderCapabilities()
        ),
        enabled=True,
        base_url="",
        models=(model,),
        default_model=model_id,
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )


def test_model_menus_keep_filtered_entries_isolated_per_state():
    """Check model menus retain distinct filters and visible entries"""
    providers = SimpleNamespace(
        list_providers=lambda: (
            _provider(provider_id="one", model_id="alpha", display_name="Alpha"),
            _provider(provider_id="two", model_id="beta", display_name="Beta"),
        )
    )
    services = SimpleNamespace(
        providers=providers, settings=SimpleNamespace(get=lambda *, key: "one")
    )
    first = TelegramMenuState(diagnostics=FakeDiagnostics())
    second = TelegramMenuState(diagnostics=FakeDiagnostics())
    first.model_filter = "alpha"
    second.model_filter = "beta"

    assert _models_view(page=0, services=services, state=first) == (0, 1)
    assert _models_view(page=0, services=services, state=second) == (0, 1)
    assert [(provider_id, model.model_id) for provider_id, model in first.model_entries] == [
        ("one", "alpha")
    ]
    assert [(provider_id, model.model_id) for provider_id, model in second.model_entries] == [
        ("two", "beta")
    ]
