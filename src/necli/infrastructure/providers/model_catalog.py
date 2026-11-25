from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.usage import input_cost_with_cache


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Store input and output prices per million tokens"""

    input_price: float
    output_price: float


@dataclass(frozen=True, slots=True)
class ModelDefinition:
    """Store a display name, accepted identifiers, and standard pricing"""

    display_name: str
    identifiers: tuple[str, ...]
    pricing: ModelPricing


MODEL_DEFINITIONS: tuple[ModelDefinition, ...] = (
    ModelDefinition(
        display_name="GPT-6.2 Astra",
        identifiers=("gpt-6.2-astra",),
        pricing=ModelPricing(input_price=8.0, output_price=40.0),
    ),
    ModelDefinition(
        display_name="GPT-6.2 Sol",
        identifiers=("gpt-6.2-sol",),
        pricing=ModelPricing(input_price=2.0, output_price=10.0),
    ),
    ModelDefinition(
        display_name="GPT-6 Astra",
        identifiers=("gpt-6-astra",),
        pricing=ModelPricing(input_price=10.0, output_price=50.0),
    ),
    ModelDefinition(
        display_name="GPT-6.1 Sol",
        identifiers=("gpt-6.1-sol",),
        pricing=ModelPricing(input_price=2.0, output_price=10.0),
    ),
    ModelDefinition(
        display_name="GPT-6.1 Terra",
        identifiers=("gpt-6.1-terra",),
        pricing=ModelPricing(input_price=1.0, output_price=5.0),
    ),
    ModelDefinition(
        display_name="GPT-6 Luna",
        identifiers=("gpt-6-luna",),
        pricing=ModelPricing(input_price=0.1, output_price=0.5),
    ),
    ModelDefinition(
        display_name="GPT-5.6 Sol",
        identifiers=("gpt-5.6-sol", "gpt-5.6"),
        pricing=ModelPricing(input_price=4.0, output_price=20.0),
    ),
    ModelDefinition(
        display_name="GPT-5.6 Terra",
        identifiers=("gpt-5.6-terra",),
        pricing=ModelPricing(input_price=2.0, output_price=12.0),
    ),
    ModelDefinition(
        display_name="GPT-5.6 Luna",
        identifiers=("gpt-5.6-luna",),
        pricing=ModelPricing(input_price=0.2, output_price=1.2),
    ),
    ModelDefinition(
        display_name="Claude Fable 5",
        identifiers=("claude-fable-5",),
        pricing=ModelPricing(input_price=10.0, output_price=50.0),
    ),
    ModelDefinition(
        display_name="Claude Opus 5",
        identifiers=("claude-opus-5",),
        pricing=ModelPricing(input_price=5.0, output_price=25.0),
    ),
    ModelDefinition(
        display_name="Claude Sonnet 5",
        identifiers=("claude-sonnet-5",),
        pricing=ModelPricing(input_price=2.0, output_price=10.0),
    ),
    ModelDefinition(
        display_name="Claude Haiku 4.5",
        identifiers=("claude-haiku-4-5-20251001", "claude-haiku-4-5"),
        pricing=ModelPricing(input_price=1.0, output_price=5.0),
    ),
    ModelDefinition(
        display_name="Gemini 3.7 Flash",
        identifiers=("gemini-3.7-flash",),
        pricing=ModelPricing(input_price=0.75, output_price=3.75),
    ),
    ModelDefinition(
        display_name="Gemini 3.6 Flash",
        identifiers=("gemini-3.6-flash",),
        pricing=ModelPricing(input_price=0.75, output_price=3.75),
    ),
    ModelDefinition(
        display_name="Gemini 3.5 Flash",
        identifiers=("gemini-3.5-flash",),
        pricing=ModelPricing(input_price=1.5, output_price=9.0),
    ),
    ModelDefinition(
        display_name="Gemini 3.5 Flash-Lite",
        identifiers=("gemini-3.5-flash-lite",),
        pricing=ModelPricing(input_price=0.3, output_price=2.5),
    ),
    ModelDefinition(
        display_name="Gemini 3.1 Pro",
        identifiers=("gemini-3.1-pro-preview",),
        pricing=ModelPricing(input_price=2.0, output_price=12.0),
    ),
    ModelDefinition(
        display_name="Gemini 3.1 Flash-Lite",
        identifiers=("gemini-3.1-flash-lite",),
        pricing=ModelPricing(input_price=0.25, output_price=1.5),
    ),
    ModelDefinition(
        display_name="Gemini 3 Flash",
        identifiers=("gemini-3-flash-preview",),
        pricing=ModelPricing(input_price=0.5, output_price=3.0),
    ),
    ModelDefinition(
        display_name="Gemini 2.5 Pro",
        identifiers=("gemini-2.5-pro",),
        pricing=ModelPricing(input_price=1.25, output_price=10.0),
    ),
    ModelDefinition(
        display_name="Gemini 2.5 Flash",
        identifiers=("gemini-2.5-flash",),
        pricing=ModelPricing(input_price=0.3, output_price=2.5),
    ),
    ModelDefinition(
        display_name="Gemini 2.5 Flash-Lite",
        identifiers=("gemini-2.5-flash-lite",),
        pricing=ModelPricing(input_price=0.1, output_price=0.4),
    ),
    ModelDefinition(
        display_name="Grok 4.6",
        identifiers=("grok-4.6", "grok-4.6-latest"),
        pricing=ModelPricing(input_price=2.0, output_price=6.0),
    ),
    ModelDefinition(
        display_name="DeepSeek V4 Pro",
        identifiers=("deepseek-v4-pro",),
        pricing=ModelPricing(input_price=1.32, output_price=3.96),
    ),
    ModelDefinition(
        display_name="DeepSeek V4 Flash",
        identifiers=("deepseek-v4-flash",),
        pricing=ModelPricing(input_price=0.44, output_price=1.32),
    ),
    ModelDefinition(
        display_name="Kimi K3",
        identifiers=("kimi-k3",),
        pricing=ModelPricing(input_price=3.0, output_price=15.0),
    ),
    ModelDefinition(
        display_name="Qwen 3.8 Max",
        identifiers=("qwen3.8-max",),
        pricing=ModelPricing(input_price=2.0, output_price=6.0),
    ),
    ModelDefinition(
        display_name="Qwen 3.8 Flash",
        identifiers=("qwen3.8-flash",),
        pricing=ModelPricing(input_price=0.15, output_price=0.47),
    ),
    ModelDefinition(
        display_name="GLM 5.3",
        identifiers=("glm-5.3",),
        pricing=ModelPricing(input_price=1.4, output_price=4.4),
    ),
    ModelDefinition(
        display_name="GLM 5.3 Flash",
        identifiers=("glm-5.3-flash",),
        pricing=ModelPricing(input_price=0.15, output_price=0.5),
    ),
    ModelDefinition(
        display_name="GPT OSS 120B",
        identifiers=("openai/gpt-oss-120b", "gpt-oss-120b"),
        pricing=ModelPricing(input_price=0.15, output_price=0.6),
    ),
    ModelDefinition(
        display_name="GPT OSS 20B",
        identifiers=("openai/gpt-oss-20b", "gpt-oss-20b"),
        pricing=ModelPricing(input_price=0.075, output_price=0.3),
    ),
)

MODEL_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude", ("claude", "fable", "opus", "sonnet", "haiku")),
    ("grok", ("grok",)),
    ("gpt", ("gpt", "openai")),
    ("qwen", ("qwen",)),
    ("kimi", ("kimi", "moonshot")),
    ("gemini", ("gemini",)),
    ("deepseek", ("deepseek",)),
    ("glm", ("glm",)),
)


def _configured_models(*, providers: tuple[Mapping[str, object], ...] = ()) -> Iterator[Mapping[str, object]]:
    """Iterate over models from provider configuration"""
    for provider in providers:
        yield from provider.get("models") or []


def _normalize_search_value(value: str) -> str:
    """Normalize a model name for tolerant comparisons"""
    return value.casefold().translate(str.maketrans("", "", " -_./"))


def _numeric_config_value(
    config: Mapping[str, object], key: str, default: int | float
) -> int | float | str:
    """Return a configuration value accepted by numeric constructors"""
    value = config.get(key)

    if value is None:
        return default

    if isinstance(value, int | float | str):
        return value

    raise TypeError(f"Configuration field {key!r} must contain a number")


def _find_configured_model(name: str, *, providers: tuple[Mapping[str, object], ...] = ()) -> Mapping[str, object] | None:
    """Find a configured model by identifier or display name"""
    target = name.strip().casefold()

    for model in _configured_models(providers=providers):
        model_id = str(model.get("id", "")).strip()
        display_name = str(model.get("display_name", "")).strip()

        if target == model_id.casefold() or target == display_name.casefold():
            return model

    return None


def _find_model_definition(name: str) -> ModelDefinition | None:
    """Find fallback metadata by identifier or display name"""
    target = name.strip().casefold()

    for definition in MODEL_DEFINITIONS:
        if target == definition.display_name.casefold():
            return definition

        if any(target == identifier.casefold() for identifier in definition.identifiers):
            return definition

    return None


def model_group(name: str) -> str:
    """Return the display family for a model name"""
    normalized_name = name.casefold()

    for group, aliases in MODEL_GROUPS:
        if any(alias in normalized_name for alias in aliases):
            return group

    return "other"


def model_group_order(group: str) -> int:
    """Return the configured display order for a model family"""
    for index, (known_group, _) in enumerate(MODEL_GROUPS):
        if known_group == group:
            return index

    return len(MODEL_GROUPS)


def cache_cost_params(usage: Mapping[str, int | float] | None) -> dict[str, int | float]:
    """Extract prompt-cache billing parameters from provider usage"""
    if usage is None:
        usage = {}

    return {
        "cache_creation_tokens": int(usage.get("cache_creation") or 0),
        "cache_creation_factor": float(usage.get("cache_creation_factor", 1.25)),
        "cache_read_tokens": int(usage.get("cache_read") or 0),
        "cache_read_factor": float(usage.get("cache_read_factor", 0.1)),
    }


def get_context_limit(model: str, *, providers: tuple[Mapping[str, object], ...] = ()) -> int:
    """Return the configured context window or the shared default"""
    configured_model = _find_configured_model(name=model)

    if configured_model is None:
        return DEFAULT_CONTEXT_LIMIT

    context_window = int(
        _numeric_config_value(config=configured_model, key="context_window", default=0)
    )

    if context_window > 0:
        return context_window

    return DEFAULT_CONTEXT_LIMIT


def normalize_model_name(model_id: str) -> str:
    """Convert an API model identifier into a readable name"""
    parts = model_id.rsplit("/", maxsplit=1)[-1].split("-")
    result = ""

    for index, part in enumerate(parts):
        if not part:
            continue

        token = part

        if part.casefold() in {"ai", "gpt", "oss", "tts"}:
            token = part.upper()
        else:
            token = part[:1].upper() + part[1:]

        if not result:
            result = token
            continue

        separator = " "

        if (
            index > 0
            and parts[index - 1].isdigit()
            and part.isdigit()
            and len(parts[index - 1]) <= 2
            and len(part) <= 2
        ):
            separator = "."

        result += separator + token

    return result


def resolve_model(name: str, *, providers: tuple[Mapping[str, object], ...] = ()) -> str | None:
    """Resolve a model query to a configured identifier or fallback display name"""
    query = name.strip()

    if not query:
        return None

    configured_model = _find_configured_model(name=query, providers=providers)

    if configured_model is not None:
        return str(configured_model.get("id", ""))

    definition = _find_model_definition(name=query)

    if definition is not None:
        return definition.display_name

    candidates: list[tuple[tuple[str, ...], str]] = []

    for model in _configured_models(providers=providers):
        model_id = str(model.get("id", "")).strip()
        display_name = str(model.get("display_name", "")).strip()
        candidates.append(((model_id, display_name), model_id))

    for known_model in MODEL_DEFINITIONS:
        candidates.append(
            (
                (known_model.display_name, *known_model.identifiers),
                known_model.display_name,
            )
        )

    query_casefold = query.casefold()
    substring_matches = {
        result
        for searchable_names, result in candidates
        if any(query_casefold in value.casefold() for value in searchable_names)
    }

    if len(substring_matches) == 1:
        return substring_matches.pop()

    normalized_query = _normalize_search_value(value=query)
    normalized_matches = {
        result
        for searchable_names, result in candidates
        if any(
            normalized_query == _normalize_search_value(value=value) for value in searchable_names
        )
    }

    if len(normalized_matches) == 1:
        return normalized_matches.pop()

    return None


def list_models(*, providers: tuple[Mapping[str, object], ...] = ()) -> list[str]:
    """List configured and fallback model names without duplicates"""
    names = {definition.display_name for definition in MODEL_DEFINITIONS}

    for model in _configured_models(providers=providers):
        model_id = str(model.get("id", "")).strip()
        display_name = str(model.get("display_name", "")).strip()
        name = display_name or model_id

        if name:
            names.add(name)

    return sorted(names, key=str.casefold)


def get_pricing(model: str, *, providers: tuple[Mapping[str, object], ...] = ()) -> tuple[float, float]:
    """Return configured or fallback token prices for a model"""
    configured_model = _find_configured_model(name=model)

    if configured_model is not None:
        input_price = float(
            _numeric_config_value(config=configured_model, key="input_price", default=0.0)
        )
        output_price = float(
            _numeric_config_value(config=configured_model, key="output_price", default=0.0)
        )

        if input_price or output_price:
            return input_price, output_price

    definition = _find_model_definition(name=model)

    if definition is not None:
        return definition.pricing.input_price, definition.pricing.output_price

    return 0.0, 0.0
