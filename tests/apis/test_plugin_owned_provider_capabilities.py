from types import SimpleNamespace

import pytest

from necli.application.providers.service import ProviderService
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_discovery import ModelDiscoveryService
from necli.infrastructure.providers.provider_admin import ProviderAdminAdapter
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


@pytest.mark.parametrize(
    "auth_kind,composite,configurable",
    [("oauth", False, False), ("none", True, False), ("api_key", False, True)],
)
def test_provider_capabilities_are_plugin_owned(tmp_path, auth_kind, composite, configurable):
    """Check renamed providers retain capabilities from their owning plugin"""
    definition = ApiProviderDefinition(
        id="arbitrary",
        name="Renamed",
        type="extension",
        base_url="",
        requires_auth=auth_kind != "none",
    )
    plugin = ProviderPlugin(
        provider_types=("extension",),
        api_formats=(),
        factory=lambda **kwargs: None,
        auth_kind=auth_kind,
        composite=composite,
        configurable=configurable,
    )
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    plugins = ProviderPluginRegistry(plugins=[plugin])
    registry = ProviderRegistry(
        configuration=configuration,
        plugins=plugins,
        settings=SimpleNamespace(get=lambda **kw: kw.get("default")),
        definitions_directory=tmp_path / "definitions",
    )
    registry.register_ephemeral_provider(definition=definition)
    discovery = ModelDiscoveryService(
        configuration=configuration, registry=registry, plugins=plugins
    )
    service = ProviderService(
        admin=ProviderAdminAdapter(
            configuration=configuration, registry=registry, plugins=plugins, discovery=discovery
        )
    )
    capabilities = service.capabilities(provider_id="arbitrary")
    assert capabilities.auth_kind == auth_kind
    assert capabilities.composite == composite
    assert capabilities.configurable == configurable
