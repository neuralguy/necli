from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from necli.application.model_request_scope import model_request_scope
from necli.core.models.provider_messages import AIMessage, AIMessageChunk
from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.infrastructure.providers.router_provider import RouterProvider

class FakeProvider:
    """Deterministic provider standing in for a configured route"""

    def __init__(self, provider_id: str, model_id: str, fail: bool) -> None:
        self.provider_id = provider_id
        self.model_id = model_id
        self.fail = fail
        self.calls = 0
        self.closed = False
        self.chunks: list[AIMessageChunk] = []
        self.model_capabilities = ModelCapabilities()

    async def ainvoke(self, messages: list, **kwargs) -> AIMessage:
        """Return a failing or successful complete response"""
        self.calls += 1

        if self.fail:
            raise RuntimeError(f"{self.provider_id} unavailable")

        return AIMessage(content=f"{self.provider_id}:{self.model_id}")

    async def astream(self, messages: list, **kwargs) -> AsyncIterator[AIMessageChunk]:
        """Deliver one or more stream chunks after a controllable delay"""
        self.calls += 1

        if self.fail:
            raise RuntimeError(f"{self.provider_id} unavailable")

        for index, chunk in enumerate(self.chunks):
            if index:
                await asyncio.sleep(0.05)

            yield chunk

    async def aclose(self) -> None:
        """Record stream closure"""
        self.closed = True

    def spend_usage(self, usage: dict) -> None:
        """Record the usage charge on the winning provider"""
        self.calls += 1


class SlowStreamProvider(FakeProvider):
    """Provider whose first chunk arrives after the configured deadline"""

    def __init__(self, provider_id: str, model_id: str, delay: float) -> None:
        super().__init__(provider_id=provider_id, model_id=model_id, fail=False)
        self.delay = delay
        self.chunks = [AIMessageChunk(content="slow")]

    async def astream(self, messages: list, **kwargs) -> AsyncIterator[AIMessageChunk]:
        """Sleep past the deadline before producing the first chunk"""
        self.calls += 1

        try:
            await asyncio.sleep(self.delay)
            yield AIMessageChunk(content="slow")
        except asyncio.CancelledError:
            self.closed = True
            raise


def _route_resolver(providers: dict[str, FakeProvider]):
    """Build a resolver for the prebuilt fake providers"""

    def resolve(*, provider_id: str, model_id: str, **kwargs) -> FakeProvider:
        """Return the prebuilt provider for one route"""
        return providers[f"{provider_id}/{model_id}"]

    return resolve


def _chunk(text: str) -> AIMessageChunk:
    """Build one stream chunk with a short text payload"""
    return AIMessageChunk(content=text)


def test_sequential_fallback_first_route_wins() -> None:
    """Assert a healthy first route answers without touching later routes"""
    first = FakeProvider(provider_id="a", model_id="m1", fail=False)
    second = FakeProvider(provider_id="b", model_id="m1", fail=False)
    providers = {"a/m1": first, "b/m1": second}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
    )

    result = asyncio.run(router.ainvoke(messages=[]))

    assert result.content == "a:m1"
    assert first.calls == 1
    assert second.calls == 0


def test_sequential_fallback_second_route() -> None:
    """Assert a failing first route falls back to the next route"""
    first = FakeProvider(provider_id="a", model_id="m1", fail=True)
    second = FakeProvider(provider_id="b", model_id="m1", fail=False)
    providers = {"a/m1": first, "b/m1": second}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
    )

    result = asyncio.run(router.ainvoke(messages=[]))

    assert result.content == "b:m1"
    assert first.calls == 1
    assert second.calls == 1


def test_sequential_fallback_exhausted() -> None:
    """Assert exhausting every route raises with all error details"""
    first = FakeProvider(provider_id="a", model_id="m1", fail=True)
    second = FakeProvider(provider_id="b", model_id="m1", fail=True)
    providers = {"a/m1": first, "b/m1": second}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
    )

    with pytest.raises(RuntimeError):
        asyncio.run(router.ainvoke(messages=[]))


def test_parallel_race_loser_cancelled() -> None:
    """Assert losing parallel attempts are cancelled and their streams closed"""
    winner = FakeProvider(provider_id="a", model_id="m1", fail=False)
    winner.chunks = [_chunk("fast")]
    loser = SlowStreamProvider(provider_id="b", model_id="m1", delay=2.0)
    providers = {"a/m1": winner, "b/m1": loser}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
        mode="parallel",
        timeout_seconds=5.0,
    )

    async def _run() -> list[str]:
        """Collect the winning stream"""
        return [chunk.content async for chunk in router.astream(messages=[])]

    delivered = asyncio.run(_run())

    assert delivered == ["fast"]
    assert winner.calls == 1
    assert loser.calls == 1
    assert loser.closed is True


def test_stream_timeout_falls_back_to_next_route() -> None:
    """Assert a first-chunk timeout cancels the attempt and tries the next route"""
    slow = SlowStreamProvider(provider_id="a", model_id="m1", delay=5.0)
    fast = FakeProvider(provider_id="b", model_id="m1", fail=False)
    fast.chunks = [_chunk("quick")]
    providers = {"a/m1": slow, "b/m1": fast}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
        timeout_seconds=0.2,
    )

    async def _run() -> list[str]:
        """Collect the winning stream"""
        return [chunk.content async for chunk in router.astream(messages=[])]

    delivered = asyncio.run(_run())

    assert delivered == ["quick"]
    assert slow.calls == 1
    assert fast.calls == 1
    assert slow.closed is True


def test_worker_waits_for_route_past_configured_first_chunk_timeout() -> None:
    """Keep the first route when a worker can wait past the configured cutoff"""
    slow = SlowStreamProvider(provider_id="a", model_id="m1", delay=0.05)
    fast = FakeProvider(provider_id="b", model_id="m1", fail=False)
    fast.chunks = [_chunk("quick")]
    router = RouterProvider(
        router_id="r", route_resolver=_route_resolver(providers={"a/m1": slow, "b/m1": fast}),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
        timeout_seconds=0.01,
    )

    async def run() -> list[str]:
        """Collect the route selected inside a worker scope"""
        async with model_request_scope(min_network_timeout=180):
            return [chunk.content async for chunk in router.astream(messages=[])]

    assert asyncio.run(run()) == ["slow"]
    assert fast.calls == 0


def test_astream_delivers_all_winning_chunks() -> None:
    """Assert astream yields the first chunk then continues the winning stream"""
    provider = FakeProvider(provider_id="a", model_id="m1", fail=False)
    provider.chunks = [_chunk("one"), _chunk("two"), _chunk("three")]
    providers = {"a/m1": provider}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}],
        timeout_seconds=5.0,
    )

    async def _run() -> list[str]:
        """Collect every delivered chunk"""
        return [chunk.content async for chunk in router.astream(messages=[])]

    delivered = asyncio.run(_run())

    assert delivered == ["one", "two", "three"]
    assert provider.calls == 1


def test_astream_falls_back_after_first_route_failure() -> None:
    """Assert astream keeps selecting until one attempt produces a chunk"""
    failing = FakeProvider(provider_id="a", model_id="m1", fail=True)
    healthy = FakeProvider(provider_id="b", model_id="m1", fail=False)
    healthy.chunks = [_chunk("recovered")]
    providers = {"a/m1": failing, "b/m1": healthy}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
    )

    async def _run() -> list[str]:
        """Collect the recovered stream"""
        return [chunk.content async for chunk in router.astream(messages=[])]

    delivered = asyncio.run(_run())

    assert delivered == ["recovered"]
    assert healthy.calls == 1


def test_spend_usage_targets_winner() -> None:
    """Assert usage is charged only to the selected provider"""
    first = FakeProvider(provider_id="a", model_id="m1", fail=True)
    second = FakeProvider(provider_id="b", model_id="m1", fail=False)
    providers = {"a/m1": first, "b/m1": second}
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers=providers),
        routes=[{"provider_id": "a", "model_id": "m1"}, {"provider_id": "b", "model_id": "m1"}],
    )

    async def run() -> None:
        """Invoke and bill inside the requesting task"""
        await router.ainvoke(messages=[])
        router.spend_usage(usage={"input_tokens": 10})
        assert router.model_capabilities is second.model_capabilities

    asyncio.run(run())
    assert second.calls == 2
    assert first.calls == 1


def test_model_capabilities_come_from_configured_route() -> None:
    """Assert pre-request router capabilities use the first configured route"""
    provider = FakeProvider(provider_id="a", model_id="m1", fail=False)
    provider.model_capabilities = ModelCapabilities(prompt_cache=PromptCacheCapability.EXPLICIT)
    router = RouterProvider(
        router_id="r",
        route_resolver=_route_resolver(providers={"a/m1": provider}),
        routes=[{"provider_id": "a", "model_id": "m1"}],
    )

    assert router.model_capabilities is provider.model_capabilities
