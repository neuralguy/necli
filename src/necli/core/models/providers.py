from dataclasses import dataclass, field
from enum import Enum
from collections.abc import Mapping
from typing import Any


class PromptCacheCapability(Enum):
    """Describe prompt-cache support"""

    NONE = "none"
    EXPLICIT = "explicit"


@dataclass(frozen=True)
class ProviderCapabilities:
    """Describe provider-wide features"""

    auth_kind: str = "none"
    model_discovery: bool = False
    usage_reporting: bool = False
    configurable: bool = True
    composite: bool = False
    prompt_cache: PromptCacheCapability = PromptCacheCapability.NONE
    streaming: bool = True
    native_tools: bool = True

    @property
    def accepts_api_key_override(self) -> bool:
        """Whether this auth mechanism accepts transient API keys."""
        return self.auth_kind == "api_key"


@dataclass(frozen=True)
class ModelCapabilities:
    """Describe model features"""

    prompt_cache: PromptCacheCapability = PromptCacheCapability.NONE
    streaming: bool = True
    native_tools: bool = True


@dataclass(frozen=True)
class ProviderDescriptor:
    """Identify a provider implementation"""

    id: str
    name: str
    capabilities: ProviderCapabilities = field(default_factory=ProviderCapabilities)
    templates: tuple["ProviderTemplate", ...] = ()


@dataclass(frozen=True)
class ProviderAction:
    """Describe a provider operation available to a user"""

    id: str
    label: str
    enabled: bool = True


@dataclass(frozen=True)
class ProviderTemplate:
    """Describe a provider setup template"""

    id: str
    name: str
    provider_type: str
    api_format: str
    base_url: str = ""
    capabilities: ProviderCapabilities = field(default_factory=ProviderCapabilities)
    defaults: dict[str, Any] = field(default_factory=dict)
    format_label_key: str = ""
    format_hint_key: str = ""
    onboarding_order: int | None = None

    def changes_format_from(self, configuration: Mapping[str, Any]) -> bool:
        """Whether switching templates changes the wire protocol."""
        return self.api_format != configuration.get("api_format")


@dataclass(frozen=True)
class ProviderCommand:
    """Carry a provider configuration update"""

    provider_id: str
    values: dict[str, Any] = field(default_factory=dict)
    action: str = "update"

    def deletes_active_provider(self, *, active_provider_id: str) -> bool:
        """Reject removal of the currently selected provider before dispatch."""
        return self.action == "remove" and self.provider_id == active_provider_id


@dataclass(frozen=True)
class AuthFlow:
    """Describe an authentication flow"""

    provider_id: str
    authenticated: bool
    status: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UsageSnapshot:
    """Carry current provider usage"""

    provider_id: str
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderView:
    """Describe a configured provider without exposing implementation objects"""

    descriptor: ProviderDescriptor
    enabled: bool
    base_url: str
    models: tuple["ModelConfigurationView", ...]
    default_model: str
    streaming: bool
    prompt_cache: bool
    prompt_cache_default: bool
    authenticated: bool
    status: str
    actions: tuple[ProviderAction, ...] = ()
    configuration: Mapping[str, Any] = field(default_factory=dict)

    @property
    def can_refresh_authenticated_usage(self) -> bool:
        """Whether an authenticated subscription supports OAuth usage refresh."""
        return self.descriptor.capabilities.auth_kind == "oauth" and self.authenticated

    def is_selected(self, *, active_provider_id: str) -> bool:
        """Whether this configured provider is the active one."""
        return self.descriptor.id == active_provider_id


@dataclass(frozen=True)
class ModelConfigurationView:
    """Describe a model available through a provider"""

    provider_id: str
    model_id: str
    display_name: str
    context_window: int
    input_price: float
    output_price: float
