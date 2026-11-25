from dataclasses import dataclass
from pathlib import Path

from necli.application.providers.service import ProviderService
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_discovery import ModelDiscoveryService
from necli.infrastructure.providers.provider_admin import ProviderAdminAdapter
from necli.infrastructure.providers.provider_plugins import ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry, build_builtin_plugins


@dataclass
class ProviderServices:
    """Own the provider service and shared plugin and provider registries"""

    providers: ProviderService
    registry: ProviderRegistry
    plugins: ProviderPluginRegistry


def create_provider_services(*, configuration: ApiConfiguration, settings: SettingsPort, definitions_directory: Path) -> ProviderServices:
    """Build provider administration with builtin plugins bound to its registry"""
    plugins = ProviderPluginRegistry(plugins=[])
    registry = ProviderRegistry(
        configuration=configuration,
        plugins=plugins,
        settings=settings,
        definitions_directory=definitions_directory,
    )
    for plugin in build_builtin_plugins(configuration=configuration, route_resolver=registry.resolve_child_provider, decision_resolver=registry.resolve_router_decision):
        plugins.register(plugin=plugin)
    discovery = ModelDiscoveryService(
        configuration=configuration,
        registry=registry,
        plugins=plugins,
    )
    providers = ProviderService(
        admin=ProviderAdminAdapter(
            configuration=configuration,
            registry=registry,
            plugins=plugins,
            discovery=discovery,
        )
    )
    return ProviderServices(providers=providers, registry=registry, plugins=plugins)
