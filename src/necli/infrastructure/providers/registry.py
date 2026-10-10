from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.provider_definitions import (
    API_FORMAT_WIRING,
    SUPPORTED_API_FORMATS,
    ApiModelInfo,
    ApiProviderDefinition,
)
from necli.core.models.providers import ProviderCapabilities, ProviderTemplate
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.anthropic import create_anthropic_provider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.chatgpt_plugin import create_chatgpt_plugin
from necli.infrastructure.providers.compatible_discovery import (
    discover_models,
    discovery_available,
    sync_prices,
)
from necli.infrastructure.providers.config import ApiConfiguration, normalize_base_url
from necli.infrastructure.providers.custom import create_custom_provider
from necli.infrastructure.providers.model_catalog import normalize_model_name
from necli.infrastructure.providers.openai import create_openai_provider
from necli.infrastructure.providers.provider_plugins import ProviderPlugin, ProviderPluginRegistry
from necli.infrastructure.providers.router import create_router_provider

_OPENAI_TYPE_ALIASES = {"openai_compatible", "openai", "custom", ""}


def _normalize_provider_wire(
    *, plugins: ProviderPluginRegistry, provider_type: str, api_format: str, base_url: str
) -> tuple[str, str, str]:
    """Return the canonical (type, api_format, base_url) triple for a provider"""

    ptype = (provider_type or "").strip().lower()
    fmt = (api_format or "").strip().lower()
    url = base_url or ""

    if ptype in {"chatgpt", "router"}:
        if not fmt:
            fmt = "openai"

        return ptype, fmt, url

    if ptype not in {*_OPENAI_TYPE_ALIASES, "anthropic", "google"}:
        definition = ApiProviderDefinition(id="", name="", type=ptype, api_format=fmt, base_url=url)
        plugin = plugins.get(definition=definition)

        if ptype in plugin.provider_types:
            return ptype, fmt, url

    if ptype == "google":
        logger.warning(
            "Provider type 'google' is retired, migrating to OpenAI-compatible. "
            "Use base_url https://generativelanguage.googleapis.com/v1beta/openai/ for Gemini"
        )
        migrated_url = url

        if "generativelanguage.googleapis.com" in url:
            migrated_url = "https://generativelanguage.googleapis.com/v1beta/openai/"

        return "openai_compatible", "openai", migrated_url

    if not fmt or fmt not in SUPPORTED_API_FORMATS:
        if ptype == "anthropic":
            fmt = "anthropic"
        else:
            if ptype and ptype not in _OPENAI_TYPE_ALIASES:
                logger.warning(f"Unknown provider type {provider_type!r}, using OpenAI-compatible")
                ptype = ""

            fmt = "openai"

    canonical_type = API_FORMAT_WIRING[fmt]["type"]
    compatible = ptype in ("", canonical_type) or (
        fmt == "openai" and ptype in _OPENAI_TYPE_ALIASES
    )

    if not compatible:
        logger.warning(
            f"Provider type {provider_type!r} conflicts with api_format {fmt!r}, using {fmt!r}"
        )

    return canonical_type, fmt, url


def _parse_model(raw: dict) -> ApiModelInfo:
    """Convert one raw model record into ApiModelInfo"""
    raw_id = raw["id"]
    raw_dn = raw.get("display_name", "")
    display_name = raw_dn

    if not raw_dn:
        display_name = normalize_model_name(raw_id)

    return ApiModelInfo(
        id=raw_id,
        display_name=display_name,
        context_window=raw.get("context_window", DEFAULT_CONTEXT_LIMIT),
        input_price=raw.get("input_price", 0.0),
        output_price=raw.get("output_price", 0.0),
    )


def _parse_streaming_flag(data: dict) -> bool:
    """Resolve the per-provider streaming toggle with a default of enabled"""
    value = data.get("streaming", True)

    if isinstance(value, bool):
        return value

    return True


def _parse_definition(*, plugins: ProviderPluginRegistry, data: dict) -> ApiProviderDefinition:
    """Convert one raw definition record into a canonical ApiProviderDefinition"""
    models = [_parse_model(raw=m) for m in data.get("models", [])]
    wire_type, wire_format, wire_url = _normalize_provider_wire(
        plugins=plugins,
        provider_type=data.get("type", "openai_compatible"),
        api_format=data.get("api_format", "openai"),
        base_url=normalize_base_url(data.get("base_url", "")),
    )
    return ApiProviderDefinition(
        id=data["id"],
        name=data.get("name", data["id"]),
        type=wire_type,
        base_url=wire_url,
        api_format=wire_format,
        models=models,
        default_model=data.get("default_model", ""),
        default_headers=data.get("default_headers", {}),
        requires_auth=data.get("requires_auth", True),
        auth_header=data.get("auth_header", "Authorization"),
        auth_prefix=data.get("auth_prefix", "Bearer"),
        max_retries=data.get("max_retries", 3),
        timeout=data.get("timeout", 300),
        proxy=data.get("proxy", ""),
        extra=data.get("extra", {}),
        enabled=data.get("enabled", True),
        streaming=_parse_streaming_flag(data=data),
    )


def _freeze_cache_value(value: Any) -> Any:
    """Convert nested keyword arguments into a deterministic hashable cache-key value"""
    if isinstance(value, dict):
        return tuple(
            sorted(
                (
                    (_freeze_cache_value(value=key), _freeze_cache_value(value=item))
                    for key, item in value.items()
                ),
                key=repr,
            )
        )

    if isinstance(value, (list, tuple)):
        return tuple(_freeze_cache_value(value=item) for item in value)

    if isinstance(value, set):
        return tuple(sorted((_freeze_cache_value(value=item) for item in value), key=repr))

    try:
        hash(value)
    except TypeError:
        return repr(value)

    return value


class ProviderRegistry:
    """Load API provider definitions and cache constructed provider instances"""

    def __init__(
        self,
        *,
        configuration: ApiConfiguration,
        plugins: ProviderPluginRegistry,
        settings: SettingsPort,
        definitions_directory: Path,
    ) -> None:
        """Store collaborators without reading files or registering plugins"""
        self._configuration = configuration
        self._plugins = plugins
        self._settings = settings
        self._definitions_directory = definitions_directory
        self._definitions: dict[str, ApiProviderDefinition] = {}
        self._instances: dict[tuple[str, str, tuple], BaseProvider] = {}
        self._loaded = False
        self._lock = threading.RLock()

    def load_all(self) -> None:
        """Load builtin definitions, user configuration, and the routers definition once"""
        with self._lock:
            if self._loaded:
                return

            self._load_builtin_definitions()
            self._load_user_configs()
            self._load_routers_definition()
            self._loaded = True

    def reload_providers(self) -> None:
        """Rebuild all definitions and clear the cached provider instances"""
        self._configuration.reset_apis_cache()

        with self._lock:
            self._definitions.clear()
            self._instances.clear()
            self._loaded = False
            self.load_all()

    def invalidate_provider_instances(self) -> None:
        """Drop cached provider instances without reloading definitions"""
        with self._lock:
            self._instances.clear()

    def register_ephemeral_provider(self, *, definition: ApiProviderDefinition) -> None:
        """Register an in-memory provider definition without persisting it to disk"""
        self.load_all()

        with self._lock:
            self._definitions[definition.id] = definition
            stale_keys = [key for key in self._instances if key[0] == definition.id]

            for key in stale_keys:
                del self._instances[key]

    def get_definition(self, *, provider_id: str) -> ApiProviderDefinition | None:
        """Return one loaded provider definition"""
        self.load_all()

        with self._lock:
            return self._definitions.get(provider_id)

    def get_definitions(self) -> dict[str, ApiProviderDefinition]:
        """Return a snapshot of loaded definitions without registry write access"""
        self.load_all()

        with self._lock:
            return dict(self._definitions)

    def resolve_child_provider(
        self, *, provider_id: str, model_id: str, **kwargs: Any
    ) -> BaseProvider:
        """Resolve a non-composite child without recursive router construction"""
        definition = self.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(provider_id)

        if self._plugins.get(definition=definition).composite:
            raise ValueError(f"Composite provider {provider_id!r} cannot be a router child")

        return self.get_provider(provider_id=provider_id, model_id=model_id, **kwargs)

    def get_provider(self, *, provider_id: str, model_id: str, **kwargs: Any) -> BaseProvider:
        """Return a provider instance cached per definition, model, and frozen arguments"""
        self.load_all()

        if kwargs:
            kwargs_key = tuple(
                sorted((key, _freeze_cache_value(value=value)) for key, value in kwargs.items())
            )
        else:
            kwargs_key = ()

        cache_key = (provider_id, model_id, kwargs_key)

        with self._lock:
            defn = self._definitions.get(provider_id)

            if defn is None:
                raise KeyError(
                    f"API provider '{provider_id}' not found. "
                    f"Available: {', '.join(self._definitions.keys())}"
                )

            if not defn.enabled:
                raise ValueError(f"API provider '{provider_id}' is disabled")

            cached = self._instances.get(cache_key)

            if cached is not None:
                return cached

            instance = self._create_instance(defn=defn, model_id=model_id, **kwargs)
            self._instances[cache_key] = instance
            return instance

    def resolve_api_model(self, *, query: str) -> tuple[str, str] | None:
        """Resolve a model query to a provider and model pair"""
        self.load_all()
        query_lower = query.lower().strip()

        with self._lock:
            definitions = list(self._definitions.values())

        for defn in definitions:
            if not defn.enabled:
                continue

            for m in defn.models:
                if m.id.lower() == query_lower or m.display_name.lower() == query_lower:
                    return (defn.id, m.id)

        matches = []

        for defn in definitions:
            if not defn.enabled:
                continue

            for m in defn.models:
                if query_lower in m.id.lower() or query_lower in m.display_name.lower():
                    matches.append((defn.id, m.id))

        if len(matches) == 1:
            return matches[0]

        return None

    def _load_builtin_definitions(self) -> None:
        """Parse builtin JSON definitions from the owned directory"""
        if not self._definitions_directory.exists():
            return

        for json_path in sorted(self._definitions_directory.glob("*.json")):
            if json_path.name.startswith("_"):
                continue

            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))

                if not isinstance(data, dict):
                    raise ValueError("root must be a JSON object")

                if "id" not in data:
                    raise ValueError("missing 'id'")

                defn = _parse_definition(plugins=self._plugins, data=data)
            except (json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as error:
                logger.warning(f"Failed to load API definition {json_path.name}: {error}")
                continue

            self._definitions[defn.id] = defn
            logger.debug(f"Loaded builtin API definition: {defn.id}")

    def _load_user_configs(self) -> None:
        """Parse user provider definitions from the owned configuration"""
        for raw in self._configuration.list_api_configs():
            if not isinstance(raw, dict) or "id" not in raw:
                continue

            try:
                defn = _parse_definition(plugins=self._plugins, data=raw)
            except (KeyError, TypeError, ValueError) as error:
                logger.warning(f"Failed to load user API config {raw.get('id')!r}: {error}")
                continue

            self._definitions[defn.id] = defn
            logger.debug(f"Loaded user API config: {defn.id}")

    def _load_routers_definition(self) -> None:
        """Build the composite routers definition from configured routes"""
        models: list[ApiModelInfo] = []

        for router in self._configuration.list_routers():
            if not router.get("enabled") or not router.get("routes"):
                continue

            route_infos: list[ApiModelInfo] = []

            for route in router["routes"]:
                definition = self._definitions.get(route["provider_id"])
                model = None

                if definition is not None:
                    model = definition.get_model_info(route["model_id"])

                if model is not None:
                    route_infos.append(model)

            first = None

            if route_infos:
                first = route_infos[0]

            input_price = 0.0
            output_price = 0.0

            if first is not None:
                input_price = first.input_price
                output_price = first.output_price

            models.append(
                ApiModelInfo(
                    id=router["id"],
                    display_name=router["name"],
                    context_window=min(
                        (model.context_window for model in route_infos),
                        default=DEFAULT_CONTEXT_LIMIT,
                    ),
                    input_price=input_price,
                    output_price=output_price,
                )
            )

        if models:
            self._definitions["routers"] = ApiProviderDefinition(
                id="routers",
                name="routers",
                type="router",
                base_url="",
                models=models,
                default_model=models[0].id,
                requires_auth=False,
            )
        else:
            self._definitions.pop("routers", None)

    def _create_instance(
        self, *, defn: ApiProviderDefinition, model_id: str, **kwargs: Any
    ) -> BaseProvider:
        """Construct one provider instance through the plugin owning its wire type"""
        if not defn.proxy:
            global_proxy = str(self._settings.get(key="proxy", default="") or "").strip()

            if global_proxy:
                defn = replace(defn, proxy=global_proxy)

        wire_type, wire_format, wire_url = _normalize_provider_wire(
            plugins=self._plugins,
            provider_type=defn.type,
            api_format=defn.api_format,
            base_url=defn.base_url,
        )

        if (wire_type, wire_format, wire_url) != (defn.type, defn.api_format, defn.base_url):
            defn = replace(defn, type=wire_type, api_format=wire_format, base_url=wire_url)

        plugin = self._plugins.get(definition=defn)
        credentials = defn.extra.get("ephemeral_credentials")

        if credentials is not None:
            instance = plugin.factory(
                definition=replace(defn, requires_auth=False),
                model_id=model_id,
                configuration=self._configuration,
                **kwargs,
            )
            instance._api_credentials = credentials
            instance._credentials_pinned = True
            instance._requires_auth = defn.requires_auth
            return instance

        return plugin.factory(
            definition=defn, model_id=model_id, configuration=self._configuration, **kwargs
        )


def build_builtin_plugins(
    *, configuration: ApiConfiguration, route_resolver: Callable[..., BaseProvider]
) -> list[ProviderPlugin]:
    """Build the builtin transport plugin descriptors with explicitly bound collaborators"""
    discovery = partial(discover_models, configuration=configuration)

    return [
        create_chatgpt_plugin(configuration=configuration),
        ProviderPlugin(
            provider_types=("router",),
            api_formats=(),
            factory=partial(create_router_provider, route_resolver=route_resolver),
            auth_kind="none",
            configurable=False,
            composite=True,
        ),
        ProviderPlugin(
            provider_types=("anthropic",),
            api_formats=("anthropic",),
            factory=create_anthropic_provider,
            prompt_cache_default=True,
            discovery=discovery,
            discovery_available=discovery_available,
            sync_prices=sync_prices,
            templates=(
                ProviderTemplate(
                    id="anthropic",
                    name="Anthropic",
                    provider_type="anthropic",
                    api_format="anthropic",
                    base_url="https://api.anthropic.com",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=False),
                    format_label_key="api.type_anthropic",
                    format_hint_key="api.type_anthropic_hint",
                    onboarding_order=2,
                ),
            ),
        ),
        ProviderPlugin(
            provider_types=("openai_compatible", "openai", "custom", ""),
            api_formats=("openai",),
            factory=create_openai_provider,
            discovery=discovery,
            discovery_available=discovery_available,
            sync_prices=sync_prices,
            templates=(
                ProviderTemplate(
                    id="openai",
                    name="OpenAI",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="https://api.openai.com/v1",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=True),
                    onboarding_order=1,
                ),
                ProviderTemplate(
                    id="google",
                    name="Google Gemini",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=False),
                    onboarding_order=3,
                ),
                ProviderTemplate(
                    id="openrouter",
                    name="OpenRouter",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="https://openrouter.ai/api/v1",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=True),
                    onboarding_order=4,
                ),
                ProviderTemplate(
                    id="groq",
                    name="Groq",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="https://api.groq.com/openai/v1",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=True),
                    onboarding_order=5,
                ),
                ProviderTemplate(
                    id="xai",
                    name="xAI Grok",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="https://api.x.ai/v1",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=True),
                    onboarding_order=6,
                ),
                ProviderTemplate(
                    id="ollama",
                    name="Ollama",
                    provider_type="openai_compatible",
                    api_format="openai",
                    base_url="http://localhost:11434/v1",
                    capabilities=ProviderCapabilities(auth_kind="none", model_discovery=True),
                    defaults={"requires_auth": False},
                    onboarding_order=7,
                ),
                ProviderTemplate(
                    id="compatible",
                    name="OpenAI-compatible",
                    provider_type="openai_compatible",
                    api_format="openai",
                    capabilities=ProviderCapabilities(auth_kind="api_key", model_discovery=True),
                    format_label_key="api.type_openai",
                    format_hint_key="api.type_openai_hint",
                ),
            ),
        ),
        ProviderPlugin(
            provider_types=(),
            api_formats=(),
            factory=create_custom_provider,
            auth_kind="api_key",
            discovery=discovery,
            discovery_available=discovery_available,
            sync_prices=sync_prices,
        ),
    ]
