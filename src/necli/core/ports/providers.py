from collections.abc import Callable
from typing import Any, Protocol

from necli.core.models.providers import (
    AuthFlow,
    ModelConfigurationView,
    ProviderCommand,
    ProviderTemplate,
    ProviderView,
    UsageSnapshot,
)


class ProviderAdminPort(Protocol):
    """Defines provider read, management, authentication, discovery, and usage operations"""

    def list_providers(self) -> tuple[ProviderView, ...]:
        """Return all configured provider views"""

    def get_provider(self, provider_id: str) -> ProviderView | None:
        """Return one configured provider view"""

    def update_provider(self, command: ProviderCommand) -> ProviderView:
        """Apply provider configuration changes"""

    def remove_provider(self, provider_id: str) -> bool:
        """Remove one provider configuration"""

    def set_credentials(self, provider_id: str, credentials: list[dict[str, Any]]) -> None:
        """Replace provider credentials"""

    def get_auth_flow(self, provider_id: str) -> AuthFlow:
        """Return provider authentication status"""

    def discover_models(self, provider_id: str) -> tuple[ModelConfigurationView, ...]:
        """Discover available provider models"""

    def get_usage(self, provider_id: str) -> UsageSnapshot:
        """Return provider usage information"""

    def set_prompt_cache(self, provider_id: str, enabled: bool) -> bool:
        """Set provider prompt-cache behavior"""

    def set_streaming(self, provider_id: str, enabled: bool) -> bool:
        """Set provider streaming behavior"""

    def execute(self, command: ProviderCommand) -> Any:
        """Execute a neutral provider management command"""

    def templates(self) -> tuple[ProviderTemplate, ...]:
        """Return provider setup templates"""

    def credentials(self, provider_id: str) -> tuple[dict[str, Any], ...]:
        """Return neutral provider credential records"""

    async def authenticate(self, provider_id: str, **options: Any) -> AuthFlow:
        """Authenticate a provider using its configured flow"""

    def disconnect(self, provider_id: str) -> AuthFlow:
        """Disconnect provider authentication"""

    def sync_models(self, provider_id: str, replace: bool = False) -> dict[str, Any]:
        """Synchronize discovered models and preserve configured defaults"""

    async def refresh_usage(self, provider_id: str, force: bool = False) -> UsageSnapshot:
        """Refresh provider usage information"""

    def subscribe_usage(
        self, provider_id: str, listener: Callable[[UsageSnapshot], None]
    ) -> Callable[[], None]:
        """Subscribe to provider usage updates"""

    def schedule_usage_refresh(self, provider_id: str, force: bool = False) -> None:
        """Schedule provider usage refresh"""

    def resolve_model(self, query: str) -> tuple[str, str] | None:
        """Resolve a model query to configured provider and model identity"""

    def routers(self) -> tuple[dict[str, Any], ...]:
        """Return configured composite model routes"""
