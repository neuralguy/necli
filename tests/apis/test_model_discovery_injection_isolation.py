from __future__ import annotations

from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_discovery import ModelDiscoveryService
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


class Settings:
    """Supply explicit generation configuration"""

    def get(self, *, key: str, default: object = None) -> object:
        """Return explicit defaults for this test runtime"""
        return default


class DiscoveryPlugin(ProviderPlugin):
    """Supply asynchronous models without provider networking"""

    def __init__(self) -> None:
        """Initialize the discovery catalog"""
        super().__init__(
            provider_types=("openai_compatible",),
            api_formats=("openai",),
            factory=lambda **kwargs: None,
            discovery=self._discover,
        )

    async def _discover(self, *, definition: ApiProviderDefinition) -> list[dict]:
        """Return a deterministic catalog"""
        return [
            {
                "id": "m-1",
                "display_name": "M One",
                "context_window": 4096,
                "input_price": 0.1,
                "output_price": 0.2,
            },
            {
                "id": "m-2",
                "display_name": "M Two",
                "context_window": 8192,
                "input_price": 0.3,
                "output_price": 0.4,
            },
        ]


def _service(
    *, configuration: ApiConfiguration, plugins: ProviderPluginRegistry, tmp_path, name: str
) -> ModelDiscoveryService:
    """Build a discovery service over isolated collaborators"""
    registry = ProviderRegistry(
        configuration=configuration,
        plugins=plugins,
        settings=Settings(),
        definitions_directory=tmp_path / f"{name}-definitions",
    )
    registry.register_ephemeral_provider(
        definition=ApiProviderDefinition(
            id="custom",
            name="Custom",
            type="openai_compatible",
            api_format="openai",
            base_url="https://example.invalid/v1",
            models=[ApiModelInfo(id="m-1", display_name="M One")],
            default_model="m-1",
            requires_auth=False,
        )
    )
    return ModelDiscoveryService(configuration=configuration, registry=registry, plugins=plugins)


def test_discovery_and_sync_use_injected_plugin_and_configuration(tmp_path) -> None:
    """Check model retrieval and add-only persistence"""
    first = ApiConfiguration(file=tmp_path / "first.json")
    second = ApiConfiguration(file=tmp_path / "second.json")
    plugins = ProviderPluginRegistry(plugins=[DiscoveryPlugin()])
    first.add_api_config(
        provider_id="custom",
        name="Custom",
        base_url="https://example.invalid/v1",
        models=[{"id": "m-1", "display_name": "M One"}],
        default_model="m-1",
    )
    second.add_api_config(
        provider_id="custom",
        name="Custom",
        base_url="https://example.invalid/v1",
        models=[{"id": "m-1", "display_name": "M One"}],
        default_model="m-1",
    )
    service = _service(configuration=first, plugins=plugins, tmp_path=tmp_path, name="first")
    other = _service(configuration=second, plugins=plugins, tmp_path=tmp_path, name="second")

    assert service.discover_models(provider_id="custom")[0]["id"] == "m-1"
    assert service.sync_models(provider_id="custom") == {
        "added": ["m-2"],
        "kept": ["m-1"],
        "removed": [],
        "total": 2,
    }
    assert [model["id"] for model in first.list_api_configs()[0]["models"]] == ["m-1", "m-2"]
    assert [model["id"] for model in second.list_api_configs()[0]["models"]] == ["m-1"]
    assert other.discover_models(provider_id="custom")[1]["id"] == "m-2"


def test_discovery_from_running_loop_returns_models_and_syncs(tmp_path) -> None:
    """Check synchronous discovery and persistence from a running event loop"""
    import asyncio

    configuration = ApiConfiguration(file=tmp_path / "running-loop.json")
    plugins = ProviderPluginRegistry(plugins=[DiscoveryPlugin()])
    configuration.add_api_config(
        provider_id="custom",
        name="Custom",
        base_url="https://example.invalid/v1",
        models=[{"id": "m-1", "display_name": "M One"}],
        default_model="m-1",
    )
    service = _service(
        configuration=configuration, plugins=plugins, tmp_path=tmp_path, name="running-loop"
    )

    async def run() -> None:
        """Exercise synchronous discovery from an active event loop"""
        assert service.discover_models(provider_id="custom")[0]["id"] == "m-1"
        assert service.sync_models(provider_id="custom")["added"] == ["m-2"]

    asyncio.run(main=run())
    assert [model["id"] for model in configuration.list_api_configs()[0]["models"]] == [
        "m-1",
        "m-2",
    ]


def test_replacement_sync_preserves_unregistered_models_and_other_configuration(tmp_path) -> None:
    """Check replacement uses registry models and stays configuration-local"""
    first = ApiConfiguration(file=tmp_path / "replace-first.json")
    second = ApiConfiguration(file=tmp_path / "replace-second.json")
    plugins = ProviderPluginRegistry(plugins=[DiscoveryPlugin()])
    first.add_api_config(
        provider_id="custom",
        name="Custom",
        base_url="https://example.invalid/v1",
        models=[
            {
                "id": "old",
                "display_name": "Old",
                "context_window": 2048,
                "input_price": 0,
                "output_price": 0,
            }
        ],
        default_model="old",
    )
    second.add_api_config(
        provider_id="custom",
        name="Custom",
        base_url="https://example.invalid/v1",
        models=[{"id": "m-1", "display_name": "M One"}],
        default_model="m-1",
    )
    service = _service(
        configuration=first, plugins=plugins, tmp_path=tmp_path, name="replace-first"
    )
    _service(configuration=second, plugins=plugins, tmp_path=tmp_path, name="replace-second")

    assert service.sync_models(provider_id="custom", replace=True) == {
        "added": ["m-1", "m-2"],
        "kept": [],
        "removed": [],
        "total": 2,
    }
    assert [model["id"] for model in first.list_api_configs()[0]["models"]] == ["old", "m-1", "m-2"]
    assert [model["id"] for model in second.list_api_configs()[0]["models"]] == ["m-1"]
