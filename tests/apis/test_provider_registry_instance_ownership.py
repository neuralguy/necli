from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from necli.core.models.agent import ModelSelection
from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


class Settings:
    """Supply explicit generation configuration"""

    def get(self, *, key: str, default: object = None) -> object:
        """Return explicit defaults for this test runtime"""
        return {"temperature": 0.4}.get(key, default)


class StubProvider:
    """Stand in for a registry-constructed provider instance"""

    def __init__(self, *, configuration: ApiConfiguration, model_id: str) -> None:
        """Record the owning configuration and constructed model"""
        self.configuration = configuration
        self.model_id = model_id

    def spend_usage(self, usage: dict) -> None:
        """Accept usage without touching any credential store"""
        return None


def _plugin(calls: list) -> ProviderPlugin:
    """Build one recording openai-compatible plugin for ownership checks"""

    def factory(
        *,
        definition: ApiProviderDefinition,
        model_id: str,
        configuration: ApiConfiguration,
        **kwargs: Any,
    ) -> StubProvider:
        """Record one construction with its owning configuration"""
        calls.append(
            {
                "configuration": configuration,
                "definition_id": definition.id,
                "model_id": model_id,
                **kwargs,
            }
        )
        return StubProvider(configuration=configuration, model_id=model_id)

    return ProviderPlugin(
        provider_types=("openai_compatible",),
        api_formats=("openai",),
        factory=factory,
        auth_kind="none",
    )


def _definition(*, provider_id: str, name: str | None = None) -> ApiProviderDefinition:
    """Build one openai-compatible definition for registry scenarios"""
    resolved_name = name

    if resolved_name is None:
        resolved_name = provider_id

    return ApiProviderDefinition(
        id=provider_id,
        name=resolved_name,
        type="openai_compatible",
        api_format="openai",
        base_url="https://example.invalid/v1",
        models=[ApiModelInfo(id="m-1", display_name="M One")],
        default_model="m-1",
        requires_auth=False,
    )


def _registry(
    *, calls: list, configuration: ApiConfiguration, definitions_directory: Path
) -> ProviderRegistry:
    """Build one owned registry over a recording plugin and explicit configuration"""
    return ProviderRegistry(
        configuration=configuration,
        plugins=ProviderPluginRegistry(plugins=[_plugin(calls)]),
        settings=Settings(),
        definitions_directory=definitions_directory,
    )


def test_registries_own_distinct_transports(tmp_path) -> None:
    """Check per-registry construction ownership, caching, and configuration isolation"""
    calls: list = []
    first_configuration = ApiConfiguration(file=tmp_path / "first.json")
    second_configuration = ApiConfiguration(file=tmp_path / "second.json")
    definitions_directory = tmp_path / "definitions"

    (tmp_path / "first.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "configured",
                        "name": "Configured",
                        "type": "openai_compatible",
                        "base_url": "https://configured.invalid/v1",
                        "models": [{"id": "m-1"}],
                    }
                ],
                "keys": {},
            }
        ),
        encoding="utf-8",
    )

    first = _registry(
        calls=calls, configuration=first_configuration, definitions_directory=definitions_directory
    )
    second = _registry(
        calls=calls, configuration=second_configuration, definitions_directory=definitions_directory
    )
    first.register_ephemeral_provider(definition=_definition(provider_id="shared"))
    second.register_ephemeral_provider(definition=_definition(provider_id="shared"))

    assert set(first.get_definitions()) == {"configured", "shared"}
    assert set(second.get_definitions()) == {"shared"}

    first_provider = first.get_provider(provider_id="shared", model_id="m-1")
    repeated = first.get_provider(provider_id="shared", model_id="m-1")
    second_provider = second.get_provider(provider_id="shared", model_id="m-1")
    optioned = first.get_provider(provider_id="shared", model_id="m-1", temperature=0.2)

    assert repeated is first_provider
    assert second_provider is not first_provider
    assert optioned is not first_provider
    assert calls == [
        {"configuration": first_configuration, "definition_id": "shared", "model_id": "m-1"},
        {"configuration": second_configuration, "definition_id": "shared", "model_id": "m-1"},
        {
            "configuration": first_configuration,
            "definition_id": "shared",
            "model_id": "m-1",
            "temperature": 0.2,
        },
    ]


def test_ephemeral_registration_replaces_without_persistence(tmp_path) -> None:
    """Check ephemeral registration drops stale instances and never persists definitions"""
    calls: list = []
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    registry = _registry(
        calls=calls, configuration=configuration, definitions_directory=tmp_path / "definitions"
    )
    registry.register_ephemeral_provider(definition=_definition(provider_id="ephemeral"))
    stale = registry.get_provider(provider_id="ephemeral", model_id="m-1")
    registry.register_ephemeral_provider(
        definition=_definition(provider_id="ephemeral", name="Updated")
    )
    fresh = registry.get_provider(provider_id="ephemeral", model_id="m-1")

    assert fresh is not stale
    assert registry.get_definition(provider_id="ephemeral").name == "Updated"
    assert not (tmp_path / "apis.json").exists()


def test_gateway_injects_registry_transport_exactly(tmp_path) -> None:
    """Check the gateway resolves transport only through the injected registry"""
    calls: list = []
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    registry = _registry(
        calls=calls, configuration=configuration, definitions_directory=tmp_path / "definitions"
    )
    registry.register_ephemeral_provider(definition=_definition(provider_id="gateway"))
    gateway = ProviderModelGateway(provider_factory=registry.get_provider, settings=Settings())
    gateway.open(
        selection=ModelSelection(provider_id="gateway", model_id="m-1", display_name="M One")
    )
    gateway.open(
        selection=ModelSelection(provider_id="gateway", model_id="m-1", display_name="M One")
    )

    assert calls == [
        {
            "configuration": configuration,
            "definition_id": "gateway",
            "model_id": "m-1",
            "temperature": 0.4,
        }
    ]
