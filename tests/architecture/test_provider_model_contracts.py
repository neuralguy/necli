from __future__ import annotations

from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.infrastructure.providers import provider_plugins

import pytest


@pytest.mark.unit
def test_provider_model_lookup_and_type_based_plugin_dispatch() -> None:
    model = ApiModelInfo(id="local-model", display_name="Local")
    definition = ApiProviderDefinition(
        id="local",
        name="Local",
        type="custom",
        base_url="http://localhost",
        models=[model],
    )
    assert definition.get_model_info("local-model") is model
    assert definition.get_model_info("Local") is model
    assert definition.get_model_info("missing") is None

    plugin = provider_plugins.ProviderPlugin(
        provider_types=("custom",),
        api_formats=(),
        factory=lambda **_: object(),
    )
    format_plugin = provider_plugins.ProviderPlugin(
        provider_types=(),
        api_formats=("openai",),
        factory=lambda **_: object(),
    )
    plugins = provider_plugins.ProviderPluginRegistry(plugins=[plugin, format_plugin])
    assert plugins.get(definition=definition) is plugin
