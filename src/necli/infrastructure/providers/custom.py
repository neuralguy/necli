from __future__ import annotations

from typing import Any

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.config import ApiConfiguration


class CustomHttpProvider(BaseProvider):
    """HTTP-провайдер с конфигурацией из ApiProviderDefinition."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._requires_auth: bool = True
        self._auth_header: str = "Authorization"
        self._auth_prefix: str = "Bearer"
        self._default_headers: dict[str, str] = {}
        self._extra_body: dict[str, Any] = {}

    def _get_api_key(self) -> str:
        return super()._get_api_key()

    def _get_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._default_headers:
            headers.update(self._default_headers)
        if self._requires_auth:
            key = self._get_api_key()
            if key:
                prefix = (self._auth_prefix + " ") if self._auth_prefix else ""
                headers[self._auth_header] = f"{prefix}{key}"
        return headers

    def _build_params(self, **kwargs: Any) -> dict[str, Any]:
        params = super()._build_params(**kwargs)
        if self._extra_body:
            for k, v in self._extra_body.items():
                params.setdefault(k, v)
        return params


def create_custom_provider(
    definition: ApiProviderDefinition,
    model_id: str,
    *, configuration: ApiConfiguration,
    **kwargs: Any,
) -> CustomHttpProvider:
    """Создаёт CustomHttpProvider из определения."""
    model_info = definition.get_model_info(model_id)
    actual_model = model_info.id if model_info else model_id

    base_url = definition.base_url.rstrip("/")
    api_url = base_url
    if not api_url.endswith("/chat/completions"):
        api_url = base_url + "/chat/completions"

    provider = CustomHttpProvider(
        configuration=configuration,
        model=actual_model,
        temperature=kwargs.get("temperature"),
        max_tokens=kwargs.get("max_tokens"),
        timeout=definition.timeout or 300,
        reasoning_effort=kwargs.get("reasoning_effort"),
        pro=kwargs.get("pro", False),
        fast=kwargs.get("fast", False),
        thinking=kwargs.get("thinking"),
    )
    provider._api_url = api_url
    provider._provider_name = definition.name
    provider._provider_id = definition.id
    provider._proxy = definition.proxy
    provider._api_credentials = configuration.get_api_credentials(provider_id=definition.id)
    provider._requires_auth = definition.requires_auth
    provider._auth_header = definition.auth_header or "Authorization"
    provider._auth_prefix = definition.auth_prefix or ""
    provider._default_headers = dict(definition.default_headers or {})
    provider.streaming = bool(getattr(definition, "streaming", True))

    # reasoning-параметры берём из definition.extra (per-provider в JSON-конфиге),
    # либо из per-model override extra.reasoning_models = {"<model_id>": "high"}.
    extra = definition.extra or {}
    prompt_cache_enabled = extra.get("prompt_cache", False)
    if isinstance(prompt_cache_enabled, str):
        # Значения, записанные прежним tri-state контрактом (auto/on/off).
        prompt_cache_enabled = {"on": True, "auto": False, "off": False}.get(
            prompt_cache_enabled.lower(), False
        )
    if not isinstance(prompt_cache_enabled, bool):
        raise ValueError(
            f"Provider {definition.id} has invalid prompt_cache value: {prompt_cache_enabled!r}"
        )
    provider._prompt_cache_enabled = prompt_cache_enabled
    provider._cache_creation_factor = float(
        extra.get("cache_creation_factor", provider._cache_creation_factor)
    )
    provider._cache_read_factor = float(extra.get("cache_read_factor", provider._cache_read_factor))
    extra_body = dict(extra.get("extra_body") or {})
    reasoning_models = extra.get("reasoning_models") or {}
    if actual_model in reasoning_models:
        extra_body["reasoning"] = reasoning_models[actual_model]
    if extra_body:
        provider._extra_body = extra_body

    logger.debug(f"Created custom provider: {definition.name} / {actual_model} @ {api_url}")
    return provider
