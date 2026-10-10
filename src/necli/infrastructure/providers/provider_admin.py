from collections.abc import Callable
from dataclasses import asdict
from types import MappingProxyType
from typing import Any

from necli.core.models.provider_definitions import ApiModelInfo, ApiProviderDefinition
from necli.core.models.providers import (
    AuthFlow,
    ModelConfigurationView,
    PromptCacheCapability,
    ProviderAction,
    ProviderCapabilities,
    ProviderCommand,
    ProviderDescriptor,
    ProviderTemplate,
    ProviderView,
    UsageSnapshot,
)
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_discovery import ModelDiscoveryService
from necli.infrastructure.providers.provider_plugins import ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


class ProviderAdminAdapter:
    """Adapt configuration and plugin operations to neutral management data"""

    def __init__(
        self,
        *,
        configuration: ApiConfiguration,
        registry: ProviderRegistry,
        plugins: ProviderPluginRegistry,
        discovery: ModelDiscoveryService,
    ) -> None:
        """Store the configuration, provider registry, plugin registry, and catalog synchronization service"""
        self._configuration = configuration
        self._registry = registry
        self._plugins = plugins
        self._discovery = discovery

    def list_providers(self) -> tuple[ProviderView, ...]:
        """Return all configured provider views including composite providers"""
        views = []

        for provider_id in self._registry.get_definitions():
            view = self.get_provider(provider_id=provider_id)

            if view is not None:
                views.append(view)

        return tuple(views)

    def get_auth_flow(self, provider_id: str) -> AuthFlow:
        """Return the configured provider authentication status"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)
        details = {}

        if plugin.authenticated is not None:
            details = plugin.authenticated()
            authenticated = bool(details.get("authenticated"))
        else:
            authenticated = bool(self._configuration.get_api_credentials(provider_id=provider_id))

        status = "ready"

        if authenticated:
            status = "authenticated"
        elif definition.requires_auth and plugin.auth_kind != "none":
            status = "authentication_required"

        return AuthFlow(
            provider_id=provider_id,
            authenticated=authenticated,
            status=status,
            details=MappingProxyType(details),
        )

    def get_provider(self, provider_id: str) -> ProviderView | None:
        """Build a configured view using the owning plugin capabilities"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            return None

        plugin = self._plugins.get(definition=definition)
        auth = self.get_auth_flow(provider_id=provider_id)
        prompt_cache = definition.extra.get("prompt_cache", plugin.prompt_cache_default)

        if isinstance(prompt_cache, str):
            cache_mode = prompt_cache.lower()

            if cache_mode == "auto":
                prompt_cache = any("claude" in model.id.lower() for model in definition.models)
            elif cache_mode == "on":
                prompt_cache = True
            elif cache_mode == "off":
                prompt_cache = False
            else:
                prompt_cache = plugin.prompt_cache_default

        if not isinstance(prompt_cache, bool):
            raise ValueError(f"Invalid prompt_cache value: {prompt_cache!r}")

        auth_kind = "none"

        if definition.requires_auth:
            auth_kind = plugin.auth_kind

        capabilities = ProviderCapabilities(
            auth_kind=auth_kind,
            model_discovery=plugin.supports_discovery(definition=definition),
            usage_reporting=plugin.usage is not None,
            configurable=plugin.configurable,
            composite=plugin.composite,
            prompt_cache=PromptCacheCapability.EXPLICIT,
            streaming=definition.streaming,
            native_tools=True,
        )
        actions = [
            ProviderAction(id="models", label="Models"),
            ProviderAction(id="streaming", label="Streaming"),
        ]

        if plugin.configurable:
            actions.extend(
                (
                    ProviderAction(id="edit", label="Edit"),
                    ProviderAction(id="remove", label="Remove"),
                )
            )

        if plugin.auth_kind == "api_key":
            actions.extend(
                (
                    ProviderAction(id="credentials", label="Credentials"),
                    ProviderAction(id="prompt_cache", label="Prompt cache"),
                )
            )
        elif plugin.auth_kind == "oauth":
            actions.extend(
                (
                    ProviderAction(id="authenticate", label="Connect"),
                    ProviderAction(id="disconnect", label="Disconnect", enabled=auth.authenticated),
                )
            )

        return ProviderView(
            descriptor=ProviderDescriptor(
                id=definition.id, name=definition.name, capabilities=capabilities
            ),
            enabled=definition.enabled,
            base_url=definition.base_url,
            models=tuple(
                ModelConfigurationView(
                    provider_id=provider_id,
                    model_id=model.id,
                    display_name=model.display_name,
                    context_window=model.context_window,
                    input_price=model.input_price,
                    output_price=model.output_price,
                )
                for model in definition.models
            ),
            default_model=definition.default_model,
            streaming=definition.streaming,
            prompt_cache=prompt_cache,
            prompt_cache_default=plugin.prompt_cache_default,
            authenticated=auth.authenticated,
            status=auth.status,
            actions=tuple(actions),
            configuration=MappingProxyType(asdict(obj=definition)),
        )

    def update_provider(self, command: ProviderCommand) -> ProviderView:
        """Apply a partial update while preserving unspecified configuration"""
        current = self._registry.get_definition(provider_id=command.provider_id)

        if current is None:
            current = ApiProviderDefinition(
                id=command.provider_id,
                name=command.provider_id,
                type="openai_compatible",
                base_url="",
            )

        values = asdict(obj=current)
        values.pop("id")
        values["provider_type"] = values.pop("type")
        updates = dict(command.values)
        configured_type = updates.pop("type", current.type)
        updates.setdefault("provider_type", configured_type)
        values.update(updates)
        self._configuration.add_api_config(provider_id=command.provider_id, **values)
        self._registry.reload_providers()
        view = self.get_provider(provider_id=command.provider_id)

        if view is None:
            raise KeyError(command.provider_id)

        return view

    def remove_provider(self, provider_id: str) -> bool:
        """Remove a configured provider and refresh the catalog"""
        removed = self._configuration.remove_api_config(provider_id=provider_id)
        self._registry.reload_providers()
        return removed

    def set_credentials(self, provider_id: str, credentials: list[dict[str, Any]]) -> None:
        """Replace configured credential records"""
        self._configuration.set_api_credentials(provider_id=provider_id, credentials=credentials)

    def discover_models(self, provider_id: str) -> tuple[ModelConfigurationView, ...]:
        """Retrieve neutral model information from the provider catalog"""
        return tuple(
            ModelConfigurationView(
                provider_id=provider_id,
                model_id=model["id"],
                display_name=model["display_name"],
                context_window=model["context_window"],
                input_price=model["input_price"],
                output_price=model["output_price"],
            )
            for model in self._discovery.discover_models(provider_id=provider_id)
        )

    def get_usage(self, provider_id: str) -> UsageSnapshot:
        """Return cached plugin usage or configured credential balances"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.usage is not None:
            values = plugin.usage()
        else:
            values = {"balance": self._configuration.get_provider_balance(provider_id=provider_id)}

        return UsageSnapshot(provider_id=provider_id, values=values)

    def set_prompt_cache(self, provider_id: str, enabled: bool) -> bool:
        """Update configured prompt caching"""
        changed = self._configuration.set_provider_prompt_cache(
            provider_id=provider_id, enabled=enabled
        )
        self._registry.reload_providers()
        return changed

    def set_streaming(self, provider_id: str, enabled: bool) -> bool:
        """Update configured streaming"""
        changed = self._configuration.set_provider_streaming(
            provider_id=provider_id, enabled=enabled
        )
        self._registry.reload_providers()
        return changed

    def templates(self) -> tuple[ProviderTemplate, ...]:
        """Return setup templates owned by registered plugins"""
        return self._plugins.templates()

    def credentials(self, provider_id: str) -> tuple[dict[str, Any], ...]:
        """Return configured neutral credential records"""
        return tuple(self._configuration.get_api_credentials(provider_id=provider_id))

    async def authenticate(self, provider_id: str, **options: Any) -> AuthFlow:
        """Run the provider authentication flow and return its status"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.authenticate is None:
            raise ValueError(f"Provider {provider_id!r} has no authentication flow")

        await plugin.authenticate(**options)
        return self.get_auth_flow(provider_id=provider_id)

    def disconnect(self, provider_id: str) -> AuthFlow:
        """Disconnect plugin authentication or clear API credentials"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.disconnect is not None:
            plugin.disconnect()
        else:
            self.set_credentials(provider_id=provider_id, credentials=[])

        return self.get_auth_flow(provider_id=provider_id)

    def sync_models(self, provider_id: str, replace: bool = False) -> dict[str, Any]:
        """Synchronize models once and return catalog change statistics"""
        return self._discovery.sync_models(provider_id=provider_id, replace=replace)

    async def refresh_usage(self, provider_id: str, force: bool = False) -> UsageSnapshot:
        """Refresh provider usage through the registered plugin"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.refresh_usage is not None:
            await plugin.refresh_usage(provider_id=provider_id, force=force)

        return self.get_usage(provider_id=provider_id)

    def subscribe_usage(
        self, provider_id: str, listener: Callable[[UsageSnapshot], None]
    ) -> Callable[[], None]:
        """Subscribe to plugin usage using neutral snapshots"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.subscribe_usage is None:
            raise ValueError(f"Provider {provider_id!r} has no usage subscription")

        def notify(values: dict[str, Any]) -> None:
            """Convert the plugin notification into a neutral usage snapshot"""
            listener(UsageSnapshot(provider_id=provider_id, values=values))

        return plugin.subscribe_usage(listener=notify)

    def schedule_usage_refresh(self, provider_id: str, force: bool = False) -> None:
        """Schedule a refresh through the registered plugin"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        plugin = self._plugins.get(definition=definition)

        if plugin.schedule_usage_refresh is not None:
            plugin.schedule_usage_refresh(provider_id=provider_id, force=force)

    def resolve_model(self, query: str) -> tuple[str, str] | None:
        """Resolve a configured provider and model query"""
        return self._registry.resolve_api_model(query=query)

    def routers(self) -> tuple[dict[str, Any], ...]:
        """Return configured composite routes"""
        return tuple(self._configuration.list_routers())

    def execute(self, command: ProviderCommand) -> Any:
        """Execute the requested provider configuration operation"""
        values = dict(command.values)
        provider_id = command.provider_id

        if command.action == "update":
            return self.update_provider(command=command)

        if command.action == "remove":
            return self.remove_provider(provider_id=provider_id)

        if command.action == "prompt_cache":
            return self.set_prompt_cache(provider_id=provider_id, enabled=values["enabled"])

        if command.action == "streaming":
            return self.set_streaming(provider_id=provider_id, enabled=values["enabled"])

        if command.action == "credentials":
            self.set_credentials(provider_id=provider_id, credentials=values["credentials"])
        elif command.action == "api_key":
            self._configuration.set_api_key(provider_id=provider_id, key=values["key"])
        elif command.action == "credential_add":
            self._configuration.add_api_credential(provider_id=provider_id, **values)
        elif command.action == "credential_remove":
            self._configuration.remove_api_credential(
                provider_id=provider_id, index=values["index"]
            )
        elif command.action == "credential_main":
            self._configuration.set_main_api_credential(
                provider_id=provider_id, index=values["index"]
            )
        elif command.action == "credential_update":
            index = values.pop("index")
            setters = {
                "name": self._configuration.set_api_credential_name,
                "proxy": self._configuration.update_api_credential_proxy,
                "balance": self._configuration.set_api_credential_balance,
                "rpm": self._configuration.set_api_credential_rpm,
            }

            for name, value in values.items():
                setters[name](provider_id=provider_id, index=index, **{name: value})

        elif command.action == "model_add":
            self._configuration.add_model_to_provider(provider_id=provider_id, **values)
        elif command.action == "model_remove":
            self._configuration.remove_model_from_provider(
                provider_id=provider_id, model_id=values["model_id"]
            )
        elif command.action == "template_create":
            template_id = values.pop("template_id")
            template = next(template for template in self.templates() if template.id == template_id)
            defaults = dict(template.defaults)
            defaults.update(values)
            defaults.setdefault("name", template.name)
            defaults.setdefault("base_url", template.base_url)
            defaults.setdefault("provider_type", template.provider_type)
            defaults.setdefault("api_format", template.api_format)
            return self.update_provider(
                command=ProviderCommand(provider_id=provider_id, values=defaults)
            )
        elif command.action == "ephemeral":
            api_key = values.pop("api_key", "")
            values["type"] = values.pop("provider_type", "openai_compatible")
            values["models"] = [ApiModelInfo(**model) for model in values.pop("models", [])]
            extra = dict(values.pop("extra", {}))
            extra["ephemeral_credentials"] = [{"key": api_key, "proxy": values.get("proxy", "")}]
            definition = ApiProviderDefinition(id=provider_id, extra=extra, **values)
            self._registry.register_ephemeral_provider(definition=definition)
            return self.get_provider(provider_id=provider_id)
        elif command.action == "router_save":
            self._configuration.save_router(router_id=provider_id, **values)
        elif command.action == "router_settings":
            self._configuration.set_router_settings(router_id=provider_id, **values)
        elif command.action == "router_enabled":
            self._configuration.set_router_enabled(router_id=provider_id, **values)
        elif command.action == "router_remove":
            self._configuration.remove_router(router_id=provider_id)
        elif command.action == "router_move":
            self._configuration.move_router_route(router_id=provider_id, **values)
        elif command.action == "router_balance":
            return self._configuration.get_router_balance(router_id=provider_id)
        elif command.action == "reload":
            self._registry.reload_providers()
            return None
        else:
            raise ValueError(f"Unknown provider command {command.action!r}")

        self._registry.reload_providers()
        return None
