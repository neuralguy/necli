from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing
from contextvars import Context, ContextVar, copy_context

from necli.core.models.provider_messages import AIMessage, AIMessageChunk, BaseMessage
from necli.core.models.providers import ModelCapabilities
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.base import BaseProvider


class RouterProvider(BaseProvider):
    """Select a single provider for each request"""

    def __init__(
        self,
        router_id: str,
        routes: list[dict],
        *,
        route_resolver: Callable[..., BaseProvider],
        timeout_seconds: float | None = None,
        parallel: bool = False,
        **provider_kwargs,
    ) -> None:
        """Store provider routes and request selection settings"""
        super().__init__(model=router_id)
        self.router_id = router_id
        self.routes = [dict(route) for route in routes]
        self.timeout_seconds = timeout_seconds
        self.parallel = parallel
        self.route_resolver = route_resolver
        self.provider_kwargs = dict(provider_kwargs)
        self._provider_name = "Routers"
        self._provider_id = "routers"
        self._selection: ContextVar[list[tuple[BaseProvider, Context] | None] | None] = ContextVar(
            f"router_selection_{id(self)}",
            default=None,
        )

    def _candidate(self, route: dict) -> BaseProvider:
        """Create the provider for one configured route"""
        return self.route_resolver(
            provider_id=route["provider_id"],
            model_id=route["model_id"],
            **self.provider_kwargs,
        )

    async def _attempt(
        self,
        route: dict,
        messages: list[BaseMessage],
        streaming: bool,
        stack: AsyncExitStack,
        kwargs: dict,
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

        async def respond() -> tuple:
            """Capture the child context after its first successful response"""
            result = await response
            return llm, stream, result, copy_context()

        return await asyncio.wait_for(fut=respond(), timeout=self.timeout_seconds)

    async def _select(
        self,
        messages: list[BaseMessage],
        streaming: bool,
        stack: AsyncExitStack,
        kwargs: dict,
    ) -> tuple:
        """Select the first successful response and cancel other requests"""
        errors = []

        if self.parallel:
            batches = [self.routes]
        else:
            batches = [[route] for route in self.routes]

        for routes in batches:
            tasks = [
                asyncio.create_task(
                    coro=self._attempt(
                        route=route,
                        messages=messages,
                        streaming=streaming,
                        stack=stack,
                        kwargs=kwargs,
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
                    self._selection.get()[0] = (result[0], result[3])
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
        self._selection.set([None])

        async with AsyncExitStack() as stack:
            _, _, result, _ = await self._select(
                messages=messages,
                streaming=False,
                stack=stack,
                kwargs=kwargs,
            )
            return result

    def astream(
        self,
        messages: list[BaseMessage],
        **kwargs,
    ) -> AsyncIterator[AIMessageChunk]:
        """Bind a fresh request selection shared with stream advancement tasks"""
        self._selection.set([None])
        return self._stream(messages=messages, **kwargs)

    async def _stream(
        self,
        messages: list[BaseMessage],
        **kwargs,
    ) -> AsyncIterator[AIMessageChunk]:
        """Deliver the winning stream without fallback after its first chunk"""
        async with AsyncExitStack() as stack:
            llm, stream, first, context = await self._select(
                messages=messages,
                streaming=True,
                stack=stack,
                kwargs=kwargs,
            )

            async def resume(operation: Awaitable) -> AIMessageChunk | None:
                """Capture child context changes after advancement or closure"""
                nonlocal context

                try:
                    return await operation
                finally:
                    context = copy_context()

            try:
                yield first

                while True:
                    try:
                        chunk = await context.run(
                            asyncio.create_task,
                            coro=resume(operation=anext(stream)),
                        )
                    except StopAsyncIteration:
                        break
                    finally:
                        self._selection.get()[0] = (llm, context)

                    yield chunk
            finally:
                try:
                    await context.run(
                        asyncio.create_task,
                        coro=resume(operation=stream.aclose()),
                    )
                finally:
                    self._selection.get()[0] = (llm, context)

    def spend_usage(self, usage: dict) -> None:
        """Charge only the provider selected for the request"""
        selection = self._selection.get()

        if selection is not None and selection[0] is not None:
            llm, context = selection[0]
            context.run(llm.spend_usage, usage=usage)

    @property
    def cache_cost_factors(self) -> tuple[float, float]:
        """Read prompt-cache billing multipliers in the winning request context"""
        selection = self._selection.get()

        if selection is not None and selection[0] is not None:
            llm, context = selection[0]
            return context.run(lambda: llm.cache_cost_factors)

        return super().cache_cost_factors

    @property
    def model_capabilities(self) -> ModelCapabilities:
        """Report capabilities from the selected or first configured route"""
        selection = self._selection.get()
        llm = None

        if selection is not None and selection[0] is not None:
            llm = selection[0][0]

        if llm is None and self.routes:
            llm = self._candidate(route=self.routes[0])

        if llm is None:
            return ModelCapabilities()

        return llm.model_capabilities
