from __future__ import annotations

import httpx

from necli.infrastructure.providers.config import ApiConfiguration
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.providers.chatgpt.auth import get_chatgpt_access
from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.infrastructure.providers.model_catalog import get_pricing


async def _fetch_chatgpt(*, provider_id: str, base_url: str, timeout: int, proxy: str) -> list[dict]:
    """Retrieve visible subscription models with OAuth authentication and token refresh"""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout=timeout, connect=30.0),
        proxy=proxy or None,
        trust_env=False,
    ) as client:
        for force_refresh in (False, True):
            token, account_id = await get_chatgpt_access(provider_id=provider_id, force_refresh=force_refresh)
            headers = {"Authorization": f"Bearer {token}"}

            if account_id:
                headers["ChatGPT-Account-Id"] = account_id

            response = await client.get(
                url=f"{base_url.rstrip('/')}/models",
                headers=headers,
                params={"client_version": "0.149.0"},
            )

            if response.status_code == 401 and not force_refresh:
                continue

            response.raise_for_status()
            data = response.json()
            break

    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ValueError("ChatGPT returned an invalid model catalog")

    result = []

    for item in sorted(data["models"], key=lambda model: model.get("priority", 0)):
        if item.get("visibility") != "list":
            continue

        input_price, output_price = get_pricing(model=item["slug"])

        result.append(
            {
                "id": item["slug"],
                "display_name": item["display_name"],
                "context_window": item.get("context_window")
                or item.get("max_context_window")
                or DEFAULT_CONTEXT_LIMIT,
                "input_price": input_price,
                "output_price": output_price,
            }
        )

    if not result:
        raise ValueError("ChatGPT returned no visible models")

    return result


async def discover_models(*, definition: ApiProviderDefinition) -> list[dict]:
    """Retrieve the catalog using the configured subscription endpoint and proxy"""
    return await _fetch_chatgpt(provider_id=definition.id, base_url=definition.base_url, timeout=definition.timeout or 30, proxy=definition.proxy)


def repair_default_model(*, definition: ApiProviderDefinition, configuration: ApiConfiguration, discovered: list[dict]) -> None:
    """Repair the subscription default when it is absent from the synchronized catalog"""
    provider = next(item for item in configuration.list_api_configs() if item["id"] == definition.id)
    model_ids = {item["id"] for item in provider["models"]}

    if provider.get("default_model") not in model_ids:
        provider["default_model"] = discovered[0]["id"]
        provider.pop("id")
        provider_type = provider.pop("type")
        configuration.add_api_config(provider_id=definition.id, provider_type=provider_type, **provider)
