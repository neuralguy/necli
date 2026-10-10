from __future__ import annotations

from typing import Any

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.custom import CustomHttpProvider, create_custom_provider


def create_openai_provider(
    definition: ApiProviderDefinition,
    model_id: str,
    *,
    configuration: ApiConfiguration,
    **kwargs: Any,
) -> CustomHttpProvider:
    """Create an OpenAI-compatible HTTP provider"""
    api_key = configuration.get_api_key(provider_id=definition.id)

    if not api_key and definition.requires_auth:
        raise ValueError(
            f"API key not set for provider '{definition.id}'. Use /api → provider → Set key."
        )

    provider = create_custom_provider(
        definition=definition, model_id=model_id, configuration=configuration, **kwargs
    )
    logger.debug(f"Created OpenAI-compatible provider: {definition.name} / {model_id}")
    return provider
