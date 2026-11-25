from collections.abc import Callable
from string import ascii_lowercase, digits
from typing import Any

from necli.core.models.providers import (
    AuthFlow,
    ModelConfigurationView,
    ProviderCapabilities,
    ProviderCommand,
    ProviderTemplate,
    ProviderView,
    UsageSnapshot,
)
from necli.core.ports.providers import ProviderAdminPort


class ProviderService:
    """Expose provider management through a neutral administration port"""

    def __init__(self, admin: ProviderAdminPort) -> None:
        """Create a service backed by provider administration"""
        self._admin = admin

    def list_providers(self) -> tuple[ProviderView, ...]:
        """Return configured provider views"""
        return self._admin.list_providers()

    def get_provider(self, provider_id: str) -> ProviderView | None:
        """Return one provider view"""
        return self._admin.get_provider(provider_id=provider_id)

    def capabilities(self, provider_id: str) -> ProviderCapabilities | None:
        """Return configured provider capabilities through its neutral view"""
        provider = self._admin.get_provider(provider_id=provider_id)

        if provider is None:
            return None

        return provider.descriptor.capabilities

    def update_provider(self, command: ProviderCommand) -> ProviderView:
        """Apply a provider configuration command"""
        return self._admin.update_provider(command=command)

    def remove_provider(self, provider_id: str) -> bool:
        """Remove one configured provider"""
        return self._admin.remove_provider(provider_id=provider_id)

    def set_credentials(self, provider_id: str, credentials: list[dict[str, Any]]) -> None:
        """Replace provider credentials"""
        self._admin.set_credentials(provider_id=provider_id, credentials=credentials)

    def get_auth_flow(self, provider_id: str) -> AuthFlow:
        """Return provider authentication status"""
        return self._admin.get_auth_flow(provider_id=provider_id)

    def discover_models(self, provider_id: str) -> tuple[ModelConfigurationView, ...]:
        """Discover provider models"""
        return self._admin.discover_models(provider_id=provider_id)

    def set_prompt_cache(self, provider_id: str, enabled: bool) -> bool:
        """Set provider prompt-cache behavior"""
        return self._admin.set_prompt_cache(provider_id=provider_id, enabled=enabled)

    def set_streaming(self, provider_id: str, enabled: bool) -> bool:
        """Set provider streaming behavior"""
        return self._admin.set_streaming(provider_id=provider_id, enabled=enabled)

    def create_custom_provider(
        self, *, name: str, template_id: str, base_url: str, api_key: str | None = None
    ) -> ProviderView:
        """Create a provider with an unused identifier and an optional explicit key choice"""
        alphabet = f"{ascii_lowercase}{digits}_-"
        base_id = "".join(
            character for character in name.lower().replace(" ", "_") if character in alphabet
        )[:40] or "custom"
        provider_id = base_id
        suffix = 2

        while provider_id == "routers" or self._admin.get_provider(provider_id=provider_id) is not None:
            provider_id = f"{base_id}-{suffix}"
            suffix += 1

        values: dict[str, Any] = {"template_id": template_id, "name": name, "base_url": base_url}

        if api_key is not None:
            values["api_key"] = api_key
            values["requires_auth"] = bool(api_key)

        return self._admin.execute(
            command=ProviderCommand(provider_id=provider_id, action="template_create", values=values),
        )

    def execute(self, command: ProviderCommand) -> Any:
        """Execute a neutral provider management command"""
        return self._admin.execute(command=command)

    def templates(self) -> tuple[ProviderTemplate, ...]:
        """Return setup templates"""
        return self._admin.templates()

    def credentials(self, provider_id: str) -> tuple[dict[str, Any], ...]:
        """Return provider credential records"""
        return self._admin.credentials(provider_id=provider_id)

    async def authenticate(self, provider_id: str, **options: Any) -> AuthFlow:
        """Authenticate a provider"""
        return await self._admin.authenticate(provider_id=provider_id, **options)

    def disconnect(self, provider_id: str) -> AuthFlow:
        """Disconnect provider authentication"""
        return self._admin.disconnect(provider_id=provider_id)

    def sync_models(self, provider_id: str, replace: bool = False) -> dict[str, Any]:
        """Synchronize provider models"""
        return self._admin.sync_models(provider_id=provider_id, replace=replace)

    def usage(self, provider_id: str) -> UsageSnapshot:
        """Return cached provider usage"""
        return self._admin.get_usage(provider_id=provider_id)

    async def refresh_usage(self, provider_id: str, force: bool = False) -> UsageSnapshot:
        """Refresh provider usage"""
        return await self._admin.refresh_usage(provider_id=provider_id, force=force)

    def subscribe_usage(self, provider_id: str, listener: Callable[[UsageSnapshot], None]) -> Callable[[], None]:
        """Subscribe to provider usage updates"""
        return self._admin.subscribe_usage(provider_id=provider_id, listener=listener)

    def schedule_usage_refresh(self, provider_id: str, force: bool = False) -> None:
        """Schedule a provider usage refresh"""
        self._admin.schedule_usage_refresh(provider_id=provider_id, force=force)

    def resolve_model(self, query: str) -> tuple[str, str] | None:
        """Resolve a model query"""
        return self._admin.resolve_model(query=query)

    def routers(self) -> tuple[dict[str, Any], ...]:
        """Return configured composite model routes"""
        return self._admin.routers()
