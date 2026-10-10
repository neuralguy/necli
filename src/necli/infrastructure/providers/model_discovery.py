import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.provider_plugins import ProviderPluginRegistry
from necli.infrastructure.providers.registry import ProviderRegistry


async def _discover_async(*, provider_id: str, deadline_seconds: float, fetch) -> list[dict]:
    """Bound discovery duration and report deadline expiration"""
    try:
        return await asyncio.wait_for(fut=fetch(), timeout=deadline_seconds)
    except asyncio.TimeoutError as error:
        raise TimeoutError(
            f"Model discovery for '{provider_id}' timed out after {deadline_seconds} seconds"
        ) from error


def _run_discovery(*, provider_id: str, deadline_seconds: float, fetch) -> list[dict]:
    """Run deadline-bound discovery in a worker thread"""
    return asyncio.run(
        main=_discover_async(
            provider_id=provider_id, deadline_seconds=deadline_seconds, fetch=fetch
        )
    )


class ModelDiscoveryService:
    """Resolve definitions through an owned registry and run catalog operations"""

    def __init__(
        self,
        *,
        configuration: ApiConfiguration,
        registry: ProviderRegistry,
        plugins: ProviderPluginRegistry,
        sync_delay_seconds: float = 60.0,
    ) -> None:
        """Store the configuration, provider registry, and plugin registry collaborators"""
        self._configuration = configuration
        self._registry = registry
        self._plugins = plugins
        self._sync_delay_seconds = sync_delay_seconds

    def reload_providers(self) -> None:
        """Rebuild definitions through the owned registry"""
        self._registry.reload_providers()

    async def _fetch_provider_models(self, provider_id: str) -> list[dict]:
        """Retrieve a catalog through the plugin owning the provider definition"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(f"Provider '{provider_id}' not found")

        plugin = self._plugins.get(definition=definition)

        if not plugin.supports_discovery(definition=definition):
            raise ValueError(
                f"Provider '{provider_id}' does not support model discovery. Add models manually"
            )

        return await plugin.discovery(definition=definition)

    def discover_models(self, provider_id: str) -> list[dict]:
        """Run discovery without nesting an event loop in the current thread"""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is not None:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    _run_discovery,
                    provider_id=provider_id,
                    deadline_seconds=5.0,
                    fetch=lambda: self._fetch_provider_models(provider_id=provider_id),
                )
                return future.result(timeout=self._sync_delay_seconds)

        return _run_discovery(
            provider_id=provider_id,
            deadline_seconds=5.0,
            fetch=lambda: self._fetch_provider_models(provider_id=provider_id),
        )

    def sync_models(self, provider_id: str, *, replace: bool = False) -> dict[str, Any]:
        """Persist add-only or replacement discovery with provider-owned synchronization policy"""
        definition = self._registry.get_definition(provider_id=provider_id)

        if definition is None:
            raise KeyError(f"Provider '{provider_id}' not found")

        plugin = self._plugins.get(definition=definition)
        discovered = self.discover_models(provider_id=provider_id)
        discovered_ids = {model["id"] for model in discovered}
        existing_by_id = {model.id: model for model in definition.models}
        added = []
        kept = []
        removed = []

        if replace:
            for old_id in set(existing_by_id) - discovered_ids:
                self._configuration.remove_model_from_provider(
                    provider_id=provider_id, model_id=old_id
                )
                removed.append(old_id)

        for model in discovered:
            if model["id"] in existing_by_id and not replace:
                kept.append(model["id"])
                continue

            if model["id"] in existing_by_id:
                self._configuration.remove_model_from_provider(
                    provider_id=provider_id, model_id=model["id"]
                )

            input_price = model["input_price"]
            output_price = model["output_price"]

            if plugin.sync_prices is not None:
                input_price, output_price = plugin.sync_prices(definition=definition, model=model)

            self._configuration.add_model_to_provider(
                provider_id=provider_id,
                model_id=model["id"],
                display_name=model["display_name"],
                context_window=model["context_window"],
                input_price=input_price,
                output_price=output_price,
            )
            added.append(model["id"])

        if plugin.after_sync is not None:
            plugin.after_sync(definition=definition, discovered=discovered)

        self.reload_providers()
        logger.info(
            f"Model sync for {provider_id}: added={len(added)}, kept={len(kept)}, removed={len(removed)}"
        )
        return {"added": added, "kept": kept, "removed": removed, "total": len(discovered_ids)}
