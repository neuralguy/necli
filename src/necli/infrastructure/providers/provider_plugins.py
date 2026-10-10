from collections.abc import Callable, Sequence
from typing import Any

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.core.models.providers import ProviderTemplate


class ProviderPlugin:
    """Associate provider type and API format with a factory"""

    def __init__(
        self,
        provider_types: tuple[str, ...],
        api_formats: tuple[str, ...],
        factory: Callable[..., Any],
        *,
        auth_kind: str = "api_key",
        authenticated: Callable[..., dict[str, Any]] | None = None,
        usage: Callable[..., dict[str, Any]] | None = None,
        prompt_cache_default: bool = False,
        authenticate: Callable[..., Any] | None = None,
        disconnect: Callable[..., Any] | None = None,
        refresh_usage: Callable[..., Any] | None = None,
        subscribe_usage: Callable[..., Any] | None = None,
        schedule_usage_refresh: Callable[..., Any] | None = None,
        configurable: bool = True,
        composite: bool = False,
        templates: tuple[ProviderTemplate, ...] = (),
        discovery: Callable[..., Any] | None = None,
        discovery_available: Callable[..., bool] | None = None,
        sync_prices: Callable[..., tuple[float, float]] | None = None,
        after_sync: Callable[..., None] | None = None,
    ) -> None:
        """Create a provider plugin"""
        self.provider_types = provider_types
        self.api_formats = api_formats
        self.factory = factory
        self.auth_kind = auth_kind
        self.authenticated = authenticated
        self.usage = usage
        self.prompt_cache_default = prompt_cache_default
        self.authenticate = authenticate
        self.disconnect = disconnect
        self.refresh_usage = refresh_usage
        self.subscribe_usage = subscribe_usage
        self.schedule_usage_refresh = schedule_usage_refresh
        self.configurable = configurable
        self.composite = composite
        self.templates = templates
        self.discovery = discovery
        self.discovery_available = discovery_available
        self.sync_prices = sync_prices
        self.after_sync = after_sync

    def supports_discovery(self, *, definition: ApiProviderDefinition) -> bool:
        """Report whether the configured provider supports the plugin catalog protocol"""
        if self.discovery is None:
            return False

        if self.discovery_available is not None:
            return self.discovery_available(definition=definition)

        return True


class ProviderPluginRegistry:
    """Own the provider plugins registered for one composition"""

    def __init__(self, *, plugins: Sequence[ProviderPlugin]) -> None:
        """Store explicitly supplied plugins without import-time registration"""
        self._plugins: list[ProviderPlugin] = list(plugins)

    def register(self, *, plugin: ProviderPlugin) -> None:
        """Append one provider plugin to this registry"""
        self._plugins.append(plugin)

    def get(self, *, definition: ApiProviderDefinition) -> ProviderPlugin:
        """Return the plugin matching a provider definition"""
        provider_type = definition.type.lower()
        api_format = definition.api_format.lower()

        for plugin in reversed(self._plugins):
            if provider_type in plugin.provider_types:
                return plugin

        for plugin in reversed(self._plugins):
            if api_format in plugin.api_formats:
                return plugin

        for plugin in reversed(self._plugins):
            if not plugin.provider_types and not plugin.api_formats:
                return plugin

        raise ValueError(f"No provider plugin for {definition.type}/{definition.api_format}")

    def templates(self) -> tuple[ProviderTemplate, ...]:
        """Return setup templates owned by registered provider plugins"""
        return tuple(template for plugin in self._plugins for template in plugin.templates)
