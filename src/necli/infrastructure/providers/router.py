from collections.abc import Callable

from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.router_provider import RouterProvider


def create_router_provider(
    definition,
    model_id: str,
    *,
    route_resolver: Callable[..., BaseProvider],
    configuration: ApiConfiguration,
    **kwargs,
) -> RouterProvider:
    """Create the configured router provider"""
    router = configuration.get_router(router_id=model_id)

    if router is None or not router.get("routes"):
        raise ValueError(f"Router '{model_id}' is not configured")

    return RouterProvider(
        router_id=model_id,
        routes=router["routes"],
        timeout_seconds=router["timeout_seconds"],
        parallel=router["parallel"],
        route_resolver=route_resolver,
        **kwargs,
    )
