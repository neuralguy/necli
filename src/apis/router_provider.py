"""Route API requests sequentially or race providers with an optional response deadline

Classes:
    RouterProvider - Selects one provider response and cancels unsuccessful contenders
        __init__ - Stores routes and request selection settings
        _candidate - Creates a provider for one route
        _attempt - Obtains a response or the first stream chunk from one provider
        _select - Selects the first successful attempt and cancels remaining attempts
        ainvoke - Returns the selected complete response
        astream - Delivers only the selected provider stream
        spend_usage - Charges usage to the selected provider
        _uses_anthropic_cache_control - Reports the applicable provider cache policy
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing

from apis.base import BaseProvider
from apis.messages import AIMessage, AIMessageChunk, BaseMessage
from apis.registry import get_provider
from config.logger import logger


class RouterProvider(BaseProvider):
    """Select a single provider for each request"""

    def __init__(
        self, router_id: str, routes: list[dict],
        timeout_seconds: float | None = None, parallel: bool = False,
        **provider_kwargs,
    ) -> None:
        """Store provider routes and request selection settings"""
        super().__init__(model=router_id)
        self.router_id = router_id
        self.routes = [dict(route) for route in routes]
        self.timeout_seconds = timeout_seconds
        self.parallel = parallel
        self.provider_kwargs = dict(provider_kwargs)
        self._provider_name = "Routers"
        self._provider_id = "routers"
        self._active_llm: BaseProvider | None = None

    def _candidate(self, route: dict) -> BaseProvider:
        """Create the provider for one configured route"""
        return get_provider(
            provider_id=route["provider_id"],
            model_id=route["model_id"],
            **self.provider_kwargs,
        )

    async def _attempt(
        self, route: dict, messages: list[BaseMessage], streaming: bool,
        stack: AsyncExitStack, kwargs: dict,
    ) -> tuple:
        """Wait for a complete response or the first stream chunk"""
        llm = self._candidate(route=route)
        stream = None

        if streaming:
            stream = await stack.enter_async_context(
                cm=aclosing(thing=llm.astream(messages=messages, **kwargs)),
            )
            response = anext(stream)
        else:
            response = llm.ainvoke(messages=messages, **kwargs)

        result = await asyncio.wait_for(fut=response, timeout=self.timeout_seconds)
        return llm, stream, result

    async def _select(
        self, messages: list[BaseMessage], streaming: bool,
        stack: AsyncExitStack, kwargs: dict,
    ) -> tuple:
        """Select the first successful response and cancel other requests"""
        errors = []
        self._active_llm = None

        if self.parallel:
            batches = [self.routes]
        else:
            batches = [[route] for route in self.routes]

        for routes in batches:
            tasks = [
                asyncio.create_task(
                    coro=self._attempt(
                        route=route, messages=messages, streaming=streaming,
                        stack=stack, kwargs=kwargs,
                    ),
                    name=f"router:{route['provider_id']}/{route['model_id']}",
                )
                for route in routes
            ]

            winner = None

            try:
                for completed in asyncio.as_completed(fs=tasks):
                    try:
                        result = await completed
                    except Exception as exc:
                        errors.append(f"{type(exc).__name__}: {exc}")
                        logger.warning(f"Router {self.router_id} attempt failed: {exc!r}")
                        continue

                    winner = result
                    self._active_llm = result[0]
                    return result
            finally:
                for task in tasks:
                    task.cancel()

                outcomes = await asyncio.gather(*tasks, return_exceptions=True)

                for outcome in outcomes:
                    if isinstance(outcome, tuple) and outcome is not winner:
                        if outcome[1] is not None:
                            await outcome[1].aclose()

        detail = "; ".join(errors)
        raise RuntimeError(
            f"Router '{self.router_id}' exhausted all {len(self.routes)} route(s): {detail}"
        )

    async def ainvoke(self, messages: list[BaseMessage], **kwargs) -> AIMessage:
        """Return the fastest successful complete response"""
        async with AsyncExitStack() as stack:
            _, _, result = await self._select(
                messages=messages, streaming=False, stack=stack, kwargs=kwargs,
            )
            return result

    async def astream(
        self, messages: list[BaseMessage], **kwargs,
    ) -> AsyncIterator[AIMessageChunk]:
        """Deliver the winning stream without fallback after its first chunk"""
        async with AsyncExitStack() as stack:
            _, stream, first = await self._select(
                messages=messages, streaming=True, stack=stack, kwargs=kwargs,
            )
            yield first

            async for chunk in stream:
                yield chunk

    def spend_usage(self, usage: dict) -> None:
        """Charge only the provider selected for the request"""
        if self._active_llm is not None:
            self._active_llm.spend_usage(usage=usage)

    def _uses_anthropic_cache_control(self) -> bool:
        """Report cache policy from the selected or first configured provider"""
        llm = self._active_llm

        if llm is None and self.routes:
            llm = self._candidate(route=self.routes[0])

        return bool(llm and llm._uses_anthropic_cache_control())
