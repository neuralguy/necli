import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Hashable
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from typing import TypeVar, cast

_Resource = TypeVar("_Resource")


class ModelRequestScope:
    """Own lazily acquired transport resources on one event loop"""

    def __init__(self, *, min_network_timeout: int) -> None:
        """Bind transport resources and their timeout floor to the running loop"""
        self.loop = asyncio.get_running_loop()
        self.min_network_timeout = min_network_timeout
        self.closed = False
        self._resources: dict[Hashable, object] = {}
        self._cleanup = AsyncExitStack()

    def acquire(
        self,
        *,
        key: Hashable,
        create: Callable[[], _Resource],
        close: Callable[[_Resource], Awaitable[None]],
    ) -> _Resource:
        """Reuse a resource by key and register cleanup on first acquisition"""
        resource = self._resources.get(key)

        if resource is None:
            resource = create()
            self._resources[key] = resource
            self._cleanup.push_async_callback(close, resource)

        return cast(_Resource, resource)

    async def aclose(self) -> None:
        """Prevent further use by inherited contexts and release owned resources"""
        self.closed = True
        self._resources.clear()
        await self._cleanup.aclose()


_CURRENT_SCOPE: ContextVar[ModelRequestScope | None] = ContextVar("model_request_scope", default=None)


def current_model_request_scope() -> ModelRequestScope | None:
    """Return the active scope only while it is open on this event loop"""
    scope = _CURRENT_SCOPE.get()

    if scope is not None and not scope.closed and scope.loop is asyncio.get_running_loop():
        return scope

    return None


def network_timeout(*, seconds: float) -> float:
    """Apply the active owner's minimum to a configured network timeout"""
    scope = current_model_request_scope()

    if scope is not None:
        return max(seconds, scope.min_network_timeout)

    return seconds


@asynccontextmanager
async def model_request_scope(*, min_network_timeout: int = 0) -> AsyncIterator[None]:
    """Give a turn or worker an independent set of transport resources"""
    scope = ModelRequestScope(min_network_timeout=min_network_timeout)
    token = _CURRENT_SCOPE.set(scope)

    try:
        yield
    finally:
        _CURRENT_SCOPE.reset(token)
        await scope.aclose()
