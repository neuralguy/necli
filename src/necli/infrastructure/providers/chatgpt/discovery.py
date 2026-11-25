from __future__ import annotations

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_catalog import get_pricing


async def discover_models(*, definition: ApiProviderDefinition) -> list[dict]:
    """Return the fixed subscription catalog without network requests"""
    result = []

    for model_id, display_name in (
        ("gpt-6-luna", "GPT-6 Luna"),
        ("gpt-6.1-terra", "GPT-6.1 Terra"),
        ("gpt-6.2-sol", "GPT-6.2 Sol"),
        ("gpt-6.2-astra", "GPT-6.2 Astra"),
    ):
        input_price, output_price = get_pricing(model=model_id)
        result.append(
            {
                "id": model_id,
                "display_name": display_name,
                "context_window": DEFAULT_CONTEXT_LIMIT,
                "input_price": input_price,
                "output_price": output_price,
            }
        )

    return result


def repair_default_model(*, definition: ApiProviderDefinition, configuration: ApiConfiguration, discovered: list[dict]) -> None:
    """Repair the subscription default when it is absent from the synchronized catalog"""
    provider = next(item for item in configuration.list_api_configs() if item["id"] == definition.id)
    model_ids = {item["id"] for item in provider["models"]}

    if provider.get("default_model") not in model_ids:
        provider["default_model"] = discovered[0]["id"]
        provider.pop("id")
        provider_type = provider.pop("type")
        configuration.add_api_config(provider_id=definition.id, provider_type=provider_type, **provider)
