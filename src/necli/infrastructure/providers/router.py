from collections.abc import Callable

from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.router_provider import RouterProvider


def create_router_provider(
    definition, model_id: str, *, route_resolver: Callable[..., BaseProvider], decision_resolver: Callable[..., tuple[BaseProvider, int]], configuration: ApiConfiguration, **kwargs,
) -> RouterProvider:
    """Create the configured router provider"""
    router = configuration.get_router(router_id=model_id)

    if router is None or not router.get("routes"):
        raise ValueError(f"Router '{model_id}' is not configured")

    provider = RouterProvider(
        router_id=model_id,
        routes=router["routes"],
        timeout_seconds=router["timeout_seconds"],
        mode=router["mode"],
        rounds=router["rounds"],
        round_delay_seconds=router["round_delay_seconds"],
        decision_route=router["decision_route"],
        routing_hint=router["routing_hint"],
        decision_resolver=decision_resolver,
        route_resolver=route_resolver,
        **kwargs,
    )
    provider._proxy = definition.proxy
    return provider
