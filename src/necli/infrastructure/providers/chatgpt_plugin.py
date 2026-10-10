import asyncio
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
    subscribe_chatgpt_usage,
)
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.provider_plugins import ProviderPlugin


def authentication_status() -> dict[str, Any]:
    """Return shared OAuth authentication through the provider hook interface"""
    return chatgpt_auth_status()


def cached_usage() -> dict[str, Any]:
    """Return shared subscription usage through the provider hook interface"""
    return get_cached_chatgpt_usage() or {}


def disconnect() -> None:
    """Clear OAuth credentials and cached usage together"""
    clear_chatgpt_auth()
    clear_chatgpt_usage_cache()


async def refresh_usage(
    *, provider_id: str, configuration: ApiConfiguration, force: bool = False
) -> dict[str, Any] | None:
    """Refresh subscription usage using this configured provider proxy"""
    provider = next(item for item in configuration.list_api_configs() if item["id"] == provider_id)
    return await refresh_chatgpt_usage(force=force, proxy=provider.get("proxy", ""))


def schedule_usage_refresh(
    *, configuration: ApiConfiguration, provider_id: str, force: bool = False
) -> None:
    """Schedule this provider subscription usage without blocking presentation"""
    asyncio.get_running_loop().create_task(
        coro=refresh_usage(provider_id=provider_id, configuration=configuration, force=force),
        name=f"provider-usage:{provider_id}",
    )


CHATGPT_PLUGIN = ProviderPlugin(
    provider_types=("chatgpt",),
    api_formats=(),
    factory=create_chatgpt_provider,
    auth_kind="oauth",
    authenticated=authentication_status,
    usage=cached_usage,
    authenticate=login_chatgpt,
    disconnect=disconnect,
    refresh_usage=refresh_usage,
    subscribe_usage=subscribe_chatgpt_usage,
    schedule_usage_refresh=schedule_usage_refresh,
    configurable=False,
    discovery=discover_models,
    after_sync=repair_default_model,
    templates=(
        ProviderTemplate(
            id="chatgpt",
            name="ChatGPT OAuth",
            provider_type="chatgpt",
            api_format="openai",
            base_url="https://chatgpt.com/backend-api/codex",
            capabilities=ProviderCapabilities(
                auth_kind="oauth", model_discovery=True, usage_reporting=True, configurable=False
            ),
            onboarding_order=0,
        ),
    ),
)


def create_chatgpt_plugin(*, configuration: ApiConfiguration) -> ProviderPlugin:
    """Bind subscription hooks to the owning provider configuration."""
    plugin = copy(CHATGPT_PLUGIN)
    plugin.after_sync = partial(repair_default_model, configuration=configuration)
    plugin.refresh_usage = partial(refresh_usage, configuration=configuration)
    plugin.schedule_usage_refresh = partial(schedule_usage_refresh, configuration=configuration)
    return plugin
