from types import SimpleNamespace

from necli.application.model_routes import ModelRouteResolver
from necli.application.providers.service import ProviderService
from necli.bootstrap.providers import create_provider_services
from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.core.models.providers import (
    ModelConfigurationView,
    ProviderCommand,
    ProviderDescriptor,
    ProviderView,
)
from necli.infrastructure.providers.config import ApiConfiguration


def test_route_resolver_uses_provider_views():
    """Assert route resolution validates neutral model IDs and uses display labels"""
    model = ModelConfigurationView(
        provider_id="p",
        model_id="m",
        display_name="Model",
        context_window=100,
        input_price=0.0,
        output_price=0.0,
    )
    view = ProviderView(
        descriptor=ProviderDescriptor(id="openai", name="Provider"),
        enabled=True,
        base_url="",
        models=(model,),
        default_model="m",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )
    settings = SimpleNamespace(
        get=lambda **kwargs: {"helper_provider": "p", "helper_model": "m"}.get(
            kwargs["key"], kwargs.get("default", "")
        )
    )

    class Providers:
        """Provide provider views to the route resolver"""

        def get_provider(self, provider_id):
            """Return the configured provider view"""
            if provider_id == "p":
                return view

            return None

    resolver = ModelRouteResolver(settings=settings, providers=Providers())

    assert resolver.configured_route(kind="helper").model_id == "m"
    assert resolver.route_label(kind="helper") == "Provider / Model"


def _service_bundle(tmp_path):
    """Use production provider composition with isolated on-disk configuration."""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    bundle = create_provider_services(
        configuration=configuration,
        settings=SimpleNamespace(get=lambda **kwargs: kwargs.get("default")),
        definitions_directory=tmp_path / "definitions",
    )
    return bundle, configuration


def test_admin_view_preserves_provider_identity_auth_and_cache_default(tmp_path):
    """Assert provider views expose configured identity and plugin-derived defaults."""
    bundle, configuration = _service_bundle(tmp_path)
    definition = ApiProviderDefinition(
        id="anthropic-custom",
        name="Team Claude",
        type="anthropic",
        api_format="anthropic",
        base_url="https://anthropic.invalid",
        models=[ApiModelInfo(id="model", display_name="Model")],
        requires_auth=True,
    )
    bundle.registry.register_ephemeral_provider(definition=definition)
    configuration.set_api_credentials(
        provider_id="anthropic-custom", credentials=[{"key": "secret"}]
    )
    view = bundle.providers.get_provider(provider_id="anthropic-custom")
    assert view.descriptor.id == "anthropic-custom"
    assert view.descriptor.name == "Team Claude"
    assert view.authenticated is True
    assert view.prompt_cache is True
    assert view.prompt_cache_default is True


def test_admin_partial_update_preserves_existing_configuration(tmp_path):
    """Assert a partial provider update preserves persisted models and metadata."""
    bundle, configuration = _service_bundle(tmp_path)
    configuration.add_api_config(
        provider_id="configured",
        name="Existing",
        provider_type="openai_compatible",
        api_format="openai",
        base_url="https://existing.invalid/v1",
        models=[{"id": "kept", "display_name": "Kept"}],
        default_model="kept",
        requires_auth=False,
    )
    bundle.registry.reload_providers()
    bundle.providers.update_provider(
        command=ProviderCommand(provider_id="configured", values={"name": "Renamed"})
    )
    saved = next(item for item in configuration.list_api_configs() if item["id"] == "configured")
    assert saved["name"] == "Renamed"
    assert saved["base_url"] == "https://existing.invalid/v1"
    assert saved["default_model"] == "kept"
    assert saved["models"][0]["id"] == "kept"
