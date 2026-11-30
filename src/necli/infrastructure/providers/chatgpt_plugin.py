from copy import copy
from functools import partial
from typing import Any

from necli.core.models.providers import ProviderCapabilities, ProviderTemplate
from necli.infrastructure.providers.chatgpt.auth import (
    chatgpt_auth_status,
    clear_chatgpt_auth,
    login_chatgpt,
)
from necli.infrastructure.providers.chatgpt.discovery import discover_models, repair_default_model
from necli.infrastructure.providers.chatgpt.transport import create_chatgpt_provider
from necli.infrastructure.providers.chatgpt.usage import (
    clear_chatgpt_usage_cache,
    get_cached_chatgpt_usage,
    refresh_chatgpt_usage,
    schedule_chatgpt_usage_refresh,
    subscribe_chatgpt_usage,
)
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.provider_plugins import ProviderPlugin


def authentication_status(*, provider_id: str) -> dict[str, Any]:
    """Return OAuth authentication for the selected provider"""
    return chatgpt_auth_status(provider_id=provider_id)


def cached_usage(*, provider_id: str) -> dict[str, Any]:
    """Return subscription usage for the selected provider"""
    return get_cached_chatgpt_usage(provider_id=provider_id) or {}


def disconnect(*, provider_id: str) -> None:
    """Clear only the selected provider credentials and cached usage"""
    clear_chatgpt_auth(provider_id=provider_id)
    clear_chatgpt_usage_cache(provider_id=provider_id)


CHATGPT_PLUGIN = ProviderPlugin(
    provider_types=("chatgpt",), api_formats=(), factory=create_chatgpt_provider,
    auth_kind="oauth", authenticated=authentication_status, usage=cached_usage,
    authenticate=login_chatgpt, disconnect=disconnect, refresh_usage=refresh_chatgpt_usage,
    subscribe_usage=subscribe_chatgpt_usage, schedule_usage_refresh=schedule_chatgpt_usage_refresh,
    configurable=False, discovery=discover_models, after_sync=repair_default_model,
    templates=(ProviderTemplate(id="chatgpt", name="ChatGPT OAuth", provider_type="chatgpt", api_format="openai", base_url="https://chatgpt.com/backend-api/codex", capabilities=ProviderCapabilities(auth_kind="oauth", model_discovery=True, usage_reporting=True, configurable=False), onboarding_order=0),),
)


def create_chatgpt_plugin(*, configuration: ApiConfiguration) -> ProviderPlugin:
    """Bind subscription hooks to the owning provider configuration."""
    plugin = copy(CHATGPT_PLUGIN)
    plugin.after_sync = partial(repair_default_model, configuration=configuration)
    return plugin
