from __future__ import annotations

from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.provider_admin import ProviderAdminAdapter
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


class Settings:
    """Supply explicit generation configuration"""

    def get(self, *, key: str, default: object = None) -> object:
        """Return explicit defaults for this test runtime"""
        return default


class FakeDiscovery:
    """Stand in for the model discovery service"""

    def __init__(self) -> None:
        """Record discovery calls without network access"""
        self.calls: list[str] = []

    def discover_models(self, *, provider_id: str) -> list[dict]:
        """Record one discovery call and return an empty catalog"""
        self.calls.append(provider_id)
        return []


def _configuration(tmp_path, name: str) -> ApiConfiguration:
    """Build one API configuration over an ephemeral file"""
    return ApiConfiguration(file=tmp_path / name)


def _plugin() -> ProviderPlugin:
    """Build one openai-compatible plugin matching the fake definition"""
    return ProviderPlugin(
        provider_types=("openai_compatible",),
        api_formats=("openai",),
        factory=lambda **kwargs: None,
        auth_kind="none",
    )


def _definition(*, provider_id: str) -> ApiProviderDefinition:
    """Build one openai-compatible definition for admin scenarios"""
    return ApiProviderDefinition(
        id=provider_id,
        name=provider_id,
        type="openai_compatible",
        api_format="openai",
        base_url="https://example.invalid/v1",
        models=[ApiModelInfo(id="m-1", display_name="M One")],
        default_model="m-1",
        requires_auth=False,
    )


def _admin(
    *,
    configuration: ApiConfiguration,
    plugins: ProviderPluginRegistry,
    discovery: FakeDiscovery,
    tmp_path,
) -> ProviderAdminAdapter:
    """Build one admin adapter over explicit collaborators"""
    registry = ProviderRegistry(
        configuration=configuration,
        plugins=plugins,
        settings=Settings(),
        definitions_directory=tmp_path / "definitions",
    )
    return ProviderAdminAdapter(
        configuration=configuration, registry=registry, plugins=plugins, discovery=discovery
    )


def test_two_admins_own_independent_configurations(tmp_path) -> None:
    """Check credentials and updates write only the injected configuration"""
    first = _configuration(tmp_path=tmp_path, name="first.json")
    second = _configuration(tmp_path=tmp_path, name="second.json")
    plugins = ProviderPluginRegistry(plugins=[_plugin()])
    discovery = FakeDiscovery()
    first_admin = _admin(
        configuration=first, plugins=plugins, discovery=discovery, tmp_path=tmp_path
    )
    _admin(configuration=second, plugins=plugins, discovery=discovery, tmp_path=tmp_path)

    command = ProviderCommand(
        provider_id="custom",
        action="update",
        values={"name": "Custom", "base_url": "https://example.invalid/v1"},
    )
    first_admin.execute(command=command)
    first_admin.execute(
        command=ProviderCommand(
            provider_id="custom", action="credentials", values={"credentials": [{"key": "k-1"}]}
        )
    )

    assert first.list_api_configs()[0]["id"] == "custom"
    assert second.list_api_configs() == []
    assert first_admin.credentials(provider_id="custom")[0]["key"] == "k-1"
    assert second.list_api_configs() == []
    assert (tmp_path / "second.json").exists() is False


def test_ephemeral_action_writes_nothing(tmp_path) -> None:
    """Check ephemeral registration stays in memory without file writes"""
    configuration = _configuration(tmp_path=tmp_path, name="ephemeral.json")
    plugins = ProviderPluginRegistry(plugins=[_plugin()])
    discovery = FakeDiscovery()
    admin = _admin(
        configuration=configuration, plugins=plugins, discovery=discovery, tmp_path=tmp_path
    )

    admin.execute(
        command=ProviderCommand(
            provider_id="temp",
            action="ephemeral",
            values={
                "name": "Temp",
                "base_url": "https://example.invalid/v1",
                "api_key": "k",
                "models": [{"id": "m-1", "display_name": "M One"}],
                "extra": {},
            },
        )
    )

    assert admin.get_provider(provider_id="temp") is not None
    assert (tmp_path / "ephemeral.json").exists() is False


def test_discovery_invokes_module_bound_async(tmp_path) -> None:
    """Check discovery calls the deadline-bound module coroutine"""
    configuration = _configuration(tmp_path=tmp_path, name="discovery.json")
    plugins = ProviderPluginRegistry(plugins=[_plugin()])
    discovery = FakeDiscovery()
    admin = _admin(
        configuration=configuration, plugins=plugins, discovery=discovery, tmp_path=tmp_path
    )
    admin.execute(
        command=ProviderCommand(
            provider_id="custom",
            action="update",
            values={"name": "Custom", "base_url": "https://example.invalid/v1"},
        )
    )

    models = admin.discover_models(provider_id="custom")

    assert models == ()
    assert discovery.calls == ["custom"]


def test_capability_views_use_injected_plugins(tmp_path) -> None:
    """Check provider views resolve plugins through the injected plugin registry"""
    configuration = _configuration(tmp_path=tmp_path, name="views.json")
    plugins = ProviderPluginRegistry(plugins=[_plugin()])
    discovery = FakeDiscovery()
    admin = _admin(
        configuration=configuration, plugins=plugins, discovery=discovery, tmp_path=tmp_path
    )
    admin.execute(
        command=ProviderCommand(
            provider_id="custom",
            action="update",
            values={"name": "Custom", "base_url": "https://example.invalid/v1"},
        )
    )

    view = admin.get_provider(provider_id="custom")

    assert view.descriptor.id == "custom"
    assert view.descriptor.capabilities.model_discovery is False
    assert view.actions[0].id == "models"
