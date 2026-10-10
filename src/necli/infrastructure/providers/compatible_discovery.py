import httpx

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.providers.config import ApiConfiguration


def discovery_available(*, definition: ApiProviderDefinition) -> bool:
    """Report whether this configured endpoint has an implemented catalog protocol"""
    local = definition.id in {"ollama", "lmstudio"} or any(
        host in definition.base_url for host in ("localhost", "127.0.0.1", "0.0.0.0")
    )
    ollama = (
        definition.type.lower() == "ollama"
        or definition.api_format.lower() == "ollama"
        or str(definition.extra.get("api", "")).lower() == "ollama"
        or "11434" in definition.base_url
    )
    return local or ollama or definition.id not in {"anthropic", "google"}


def sync_prices(*, definition: ApiProviderDefinition, model: dict) -> tuple[float, float]:
    """Select the existing compatible synchronization pricing policy"""
    if definition.id in {"openai", "anthropic", "google", "xai"}:
        return 0.0, 0.0

    return model["input_price"], model["output_price"]


async def fetch_openai_catalog(
    *, base_url: str, headers: dict[str, str], timeout: int
) -> list[dict]:
    """Retrieve and normalize an OpenAI-compatible model catalog"""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout=timeout, connect=30.0), trust_env=False
    ) as client:
        response = await client.get(url=f"{base_url.rstrip('/')}/models", headers=headers)

        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}: {response.text[:300]}")

        data = response.json()

    items = data

    if isinstance(data, dict):
        items = data.get("data")

    if not isinstance(items, list):
        raise ValueError(f"Unexpected response format: {str(data)[:300]}")

    result = []

    for item in items:
        if not isinstance(item, dict):
            continue

        model_id = item.get("id") or item.get("model") or item.get("name")

        if not model_id:
            continue

        context_window = (
            item.get("context_length")
            or item.get("context_window")
            or (item.get("top_provider") or {}).get("context_length")
            or DEFAULT_CONTEXT_LIMIT
        )
        pricing = item.get("pricing") or {}
        input_price = 0.0
        output_price = 0.0

        if pricing:
            try:
                input_price = float(pricing.get("prompt", 0) or 0)
                output_price = float(pricing.get("completion", 0) or 0)

                if 0 < input_price < 0.001:
                    input_price *= 1_000_000

                if 0 < output_price < 0.001:
                    output_price *= 1_000_000
            except (TypeError, ValueError):
                input_price = 0.0
                output_price = 0.0

        result.append(
            {
                "id": model_id,
                "display_name": item.get("name") or item.get("display_name") or model_id,
                "context_window": int(context_window),
                "input_price": input_price,
                "output_price": output_price,
            }
        )

    return result


async def fetch_ollama_catalog(*, base_url: str, timeout: int) -> list[dict]:
    """Retrieve and normalize a local Ollama model catalog"""
    url = f"{base_url.rstrip('/').removesuffix('/v1')}/api/tags"

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout=timeout, connect=30.0), trust_env=False
    ) as client:
        response = await client.get(url=url)

        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}: {response.text[:300]}")

        data = response.json()

    result = []

    for model in data.get("models", []):
        if not isinstance(model, dict):
            continue

        name = model.get("name") or model.get("model")

        if not name:
            continue

        context_window = (model.get("details") or {}).get("context_length") or 32768
        size_gb = (model.get("size") or 0) / 1073741824
        display_name = name

        if size_gb:
            display_name = f"{name} ({size_gb:.1f}GB)"

        result.append(
            {
                "id": name,
                "display_name": display_name,
                "context_window": int(context_window),
                "input_price": 0.0,
                "output_price": 0.0,
            }
        )

    return result


async def discover_models(
    *, definition: ApiProviderDefinition, configuration: ApiConfiguration
) -> list[dict]:
    """Select the local or compatible protocol for this provider endpoint"""
    if not discovery_available(definition=definition):
        raise ValueError(
            f"Провайдер '{definition.id}' не предоставляет endpoint /models. Модели нужно добавлять вручную."
        )

    timeout = definition.timeout or 30
    explicit_ollama = (
        definition.type.lower() == "ollama"
        or definition.api_format.lower() == "ollama"
        or str(definition.extra.get("api", "")).lower() == "ollama"
    )

    if explicit_ollama or definition.id == "ollama" or "11434" in definition.base_url:
        return await fetch_ollama_catalog(base_url=definition.base_url, timeout=timeout)

    local = definition.id in {"ollama", "lmstudio"} or any(
        host in definition.base_url for host in ("localhost", "127.0.0.1", "0.0.0.0")
    )
    headers = {"Content-Type": "application/json", **definition.default_headers}

    if definition.requires_auth and not local:
        api_key = configuration.get_api_key(provider_id=definition.id)

        if not api_key:
            raise ValueError(f"API ключ для '{definition.id}' не установлен")

        prefix = ""

        if definition.auth_prefix:
            prefix = f"{definition.auth_prefix} "

        headers[definition.auth_header or "Authorization"] = f"{prefix}{api_key}"

    try:
        return await fetch_openai_catalog(
            base_url=definition.base_url, headers=headers, timeout=timeout
        )
    except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as error:
        if local:
            raise ValueError(
                f"Local server not reachable at {definition.base_url}. Start the server (e.g. 'ollama serve' or LM Studio) and retry."
            ) from error

        raise
