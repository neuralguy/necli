import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.config import ApiConfiguration
from necli.infrastructure.providers.model_gateway import ProviderModelConversation
from necli.infrastructure.providers.router_provider import RouterProvider


def _router(*, answer="2", decision_route=None):
    """Build isolated candidates and a controllable decision provider"""
    first = Mock(spec=BaseProvider)
    first.ainvoke = AsyncMock(return_value=AIMessage(content="strong"))
    second = Mock(spec=BaseProvider)
    second.ainvoke = AsyncMock(return_value=AIMessage(content="simple"))
    decision = Mock(spec=BaseProvider)
    decision.ainvoke = AsyncMock(
        return_value=AIMessage(
            content=answer, usage_metadata={"input_tokens": 20, "output_tokens": 1}
        )
    )
    resolver = Mock(return_value=(decision, 4096))
    router = RouterProvider(
        router_id="r",
        routes=[
            {"provider_id": "p", "model_id": "strong"},
            {"provider_id": "p", "model_id": "simple"},
        ],
        route_resolver=lambda *, provider_id, model_id, **kwargs: {
            "strong": first,
            "simple": second,
        }[model_id],
        mode="automatic",
        decision_route=decision_route,
        decision_resolver=resolver,
        routing_hint="Use simple for translations",
    )
    return router, first, second, decision, resolver


@pytest.mark.parametrize(
    "answer,expected",
    [("1", "strong"), ("2", "simple"), ("0", "strong"), ("3", "strong"), ("invalid", "strong")],
)
async def test_decision_answer_selects_route_or_falls_back_to_strongest(answer, expected):
    """Select valid candidates and fall back on malformed decisions"""
    router, first, second, decision, resolver = _router(answer=answer)
    messages = [
        HumanMessage(content="Translate this"),
        ToolMessage(content="previous result", tool_call_id="t"),
    ]
    result = await router.ainvoke(messages=messages, tools=[{"name": "read"}])
    assert result.content == expected
    resolver.assert_called_once_with(route=None)
    sent = decision.ainvoke.call_args.kwargs
    assert set(sent) == {"messages"}
    assert "Use simple for translations" in sent["messages"][0].content
    assert "tool: previous result" in sent["messages"][1].content
    assert sent["messages"][0].content.index("1: p/strong") < sent["messages"][0].content.index(
        "2: p/simple"
    )
    decision.spend_usage.assert_called_once_with(
        usage={"input": 20, "output": 1, "cache_read": 0, "cache_creation": 0}
    )

    if expected == "simple":
        first.ainvoke.assert_not_called()
        assert second.ainvoke.call_args.kwargs["messages"] is messages


@pytest.mark.parametrize(
    "answer,expected",
    [
        ({"type": "choice", "choice": "2"}, "simple"),
        ({"type": "choice", "choice": "9"}, "strong"),
        ({"type": "score", "choice": "2"}, "strong"),
    ],
)
async def test_jev_decision_request_and_invalid_answer_fallback(monkeypatch, answer, expected):
    """Send the documented typed Choice request and reject invalid answers"""
    router, _, _, _, _ = _router()
    router.decision_kind = "jev"
    router.jev_api_key = "private-key"
    captured = {}

    async def handle(request):
        """Capture the Jev request and return a controlled answer"""
        captured["request"] = request
        return httpx.Response(status_code=200, json={"answers": {"route": answer}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler=handle))
    monkeypatch.setattr(
        "necli.infrastructure.providers.router_provider.httpx.AsyncClient", lambda **kwargs: client
    )
    result = await router.ainvoke(messages=[HumanMessage(content="Translate this")])
    assert result.content == expected
    request = captured["request"]
    assert str(request.url) == "https://api.typesafe.ai/v1/systemone"
    assert request.headers["authorization"] == "Bearer private-key"
    payload = json.loads(request.content)
    assert payload["model"] == "jev-latest"
    assert payload["state"] == "user: Translate this"
    assert payload["questions"]["route"]["type"] == "choice"
    assert list(payload["questions"]["route"]["criteria"]) == ["1", "2"]


async def test_pinned_route_survives_failures_and_resets_next_turn():
    """Retry the pinned candidate and classify only a fresh user turn"""
    router, first, second, decision, _ = _router()
    second.ainvoke.side_effect = RuntimeError("offline")
    state = {}

    with pytest.raises(RuntimeError, match="exhausted all 1 route"):
        await router.ainvoke(messages=[], routing_state=state)

    assert state == {"r": [{"provider_id": "p", "model_id": "simple"}]}
    decision.ainvoke.return_value = AIMessage(content="1")
    second.ainvoke.side_effect = None
    assert (await router.ainvoke(messages=[], routing_state=state)).content == "simple"
    assert (await router.ainvoke(messages=[], routing_state=state)).content == "simple"
    assert decision.ainvoke.await_count == 1
    assert second.ainvoke.await_count == 3
    first.ainvoke.assert_not_called()
    assert (await router.ainvoke(messages=[], routing_state={})).content == "strong"
    assert decision.ainvoke.await_count == 2


async def test_executor_failure_propagates_and_decision_failure_uses_strongest():
    """Propagate executor failures and use the strongest model on classifier failure"""
    router, first, second, decision, resolver = _router()
    second.ainvoke.side_effect = RuntimeError("offline")

    with pytest.raises(RuntimeError, match="offline"):
        await router.ainvoke(messages=[])

    first.ainvoke.assert_not_called()
    assert decision.ainvoke.await_count == 1
    decision.ainvoke.side_effect = httpx.ConnectError(message="offline")
    assert (await router.ainvoke(messages=[])).content == "strong"
    resolver.side_effect = ValueError("missing helper")
    assert (await router.ainvoke(messages=[])).content == "strong"


async def test_decision_timeout_falls_back_and_cancellation_skips_execution():
    """Bound decision latency and propagate cancellation without executor requests"""
    router, first, second, decision, _ = _router()

    async def wait(**kwargs):
        """Wait until the request is timed out or cancelled"""
        await asyncio.sleep(delay=10)

    decision.ainvoke.side_effect = wait
    router.timeout_seconds = 0.01
    assert (await router.ainvoke(messages=[])).content == "strong"
    first.ainvoke.reset_mock()
    router.timeout_seconds = None
    task = asyncio.create_task(coro=router.ainvoke(messages=[]))
    await asyncio.sleep(delay=0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    first.ainvoke.assert_not_called()
    second.ainvoke.assert_not_called()


async def test_stream_selection_and_separate_billing():
    """Keep the selected stream and bill decision and executor independently"""
    route = {"provider_id": "p", "model_id": "judge"}
    router, first, second, decision, resolver = _router(decision_route=route)

    async def stream(**kwargs):
        """Yield the selected model response"""
        yield AIMessageChunk(content="one")
        yield AIMessageChunk(content="two")

    second.astream = stream
    assert [chunk.content async for chunk in router.astream(messages=[])] == ["one", "two"]
    router.spend_usage(usage={"input": 10, "output": 2})
    second.spend_usage.assert_called_once_with(usage={"input": 10, "output": 2})
    first.spend_usage.assert_not_called()
    decision.spend_usage.assert_called_once()
    resolver.assert_called_once_with(route=route)


async def test_concurrent_requests_keep_independent_selection():
    """Keep candidate selection and billing local to concurrent requests"""
    router, first, second, decision, _ = _router()

    async def classify(*, messages):
        """Choose a candidate from each request's own task text"""
        await asyncio.sleep(delay=0)

        if "hard" in messages[1].content:
            return AIMessage(content="1")

        return AIMessage(content="2")

    decision.ainvoke.side_effect = classify

    async def invoke(*, text):
        """Invoke and bill one request within its owning task"""
        result = await router.ainvoke(messages=[HumanMessage(content=text)])
        router.spend_usage(usage={"input": 1})
        return result.content

    results = await asyncio.gather(invoke(text="hard"), invoke(text="easy"))
    assert results == ["strong", "simple"]
    first.spend_usage.assert_called_once_with(usage={"input": 1})
    second.spend_usage.assert_called_once_with(usage={"input": 1})


async def test_stream_failure_does_not_switch_after_first_chunk():
    """Propagate a selected stream failure without splicing another model"""
    router, first, second, _, _ = _router()

    async def stream(**kwargs):
        """Fail only after visible output has begun"""
        yield AIMessageChunk(content="visible")
        raise RuntimeError("stream failed")

    second.astream = stream
    output = []

    with pytest.raises(RuntimeError, match="stream failed"):
        async for chunk in router.astream(messages=[]):
            output.append(chunk.content)

    assert output == ["visible"]
    first.ainvoke.assert_not_called()
    first.astream.assert_not_called()


async def test_classification_context_is_bounded_and_text_only():
    """Trim long text and omit image payloads from the classifier request"""
    router, _, _, decision, _ = _router()
    await router.ainvoke(
        messages=[
            HumanMessage(
                content=[
                    {"type": "text", "text": "word " * 10000},
                    {"type": "image_url", "image_url": {"url": "private-image"}},
                ]
            )
        ]
    )
    sent = decision.ainvoke.call_args.kwargs["messages"][1].content
    assert "private-image" not in sent
    assert len(sent) < 20000


@pytest.mark.parametrize("parallel,mode", [(False, "sequential"), (True, "parallel")])
def test_legacy_parallel_flag_migrates_and_settings_survive_edits(tmp_path, parallel, mode):
    """Migrate legacy settings while preserving decision settings across edits"""
    config = ApiConfiguration(file=tmp_path / "apis.json")
    routes = [{"provider_id": "p", "model_id": "a"}, {"provider_id": "p", "model_id": "b"}]
    config._save_apis(data={"routers": [{"id": "r", "routes": routes, "parallel": parallel}]})
    assert config.get_router(router_id="r")["mode"] == mode
    config.set_router_settings(
        router_id="r",
        mode="automatic",
        routing_hint="test",
        decision_route=routes[0],
        decision_kind="jev",
        jev_api_key="secret",
    )
    config.save_router(router_id="r", name="renamed", routes=routes)
    config.move_router_route(router_id="r", index=1, offset=-1)
    config.set_router_settings(router_id="r", timeout_seconds=2)
    saved = config.get_router(router_id="r")
    assert saved["mode"] == "automatic"
    assert saved["routing_hint"] == "test"
    assert saved["decision_route"] == routes[0]
    assert saved["decision_kind"] == "jev"
    assert ApiConfiguration(file=config.file).get_router(router_id="r")["jev_api_key"] == "secret"
    assert saved["routes"] == list(reversed(routes))
    assert "parallel" not in json.loads(s=config.file.read_text(encoding="utf-8"))["routers"][0]

    with pytest.raises(ValueError):
        config.set_router_settings(
            router_id="r", decision_route={"provider_id": "routers", "model_id": "r"}
        )


async def test_automatic_routing_end_to_end_with_helper_reconfiguration(tmp_path, monkeypatch):
    """Exercise persisted configuration through the actual registry and HTTP adapters"""
    config = ApiConfiguration(file=tmp_path / "apis.json")
    config._save_apis(
        data={
            "providers": [
                {
                    "id": "p",
                    "name": "P",
                    "type": "openai_compatible",
                    "base_url": "https://example.invalid/v1",
                    "requires_auth": False,
                    "models": [
                        {"id": name, "display_name": name, "context_window": 4096}
                        for name in ("strong", "simple", "judge", "judge2")
                    ],
                }
            ]
        }
    )
    config.save_router(
        router_id="r",
        name="Automatic",
        routes=[
            {"provider_id": "p", "model_id": "strong"},
            {"provider_id": "p", "model_id": "simple"},
        ],
    )
    config.set_router_settings(router_id="r", mode="automatic")
    values = {"helper_provider": "p", "helper_model": "judge"}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    services = create_provider_services(
        configuration=config, settings=settings, definitions_directory=tmp_path / "definitions"
    )
    calls = []

    async def handle(request):
        """Return deterministic protocol responses for decision and executor calls"""
        body = json.loads(s=request.content)
        calls.append(body)
        content = body["model"]

        if content.startswith("judge"):
            content = "2"

        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1},
            },
        )

    original = BaseProvider._http_client_kwargs

    def client_kwargs(self, dynamic_timeout):
        """Keep the real request pipeline with an in-process HTTP transport"""
        result = original(self, dynamic_timeout=dynamic_timeout)
        result["transport"] = httpx.MockTransport(handler=handle)
        return result

    monkeypatch.setattr(BaseProvider, "_http_client_kwargs", client_kwargs)
    router = services.registry.get_provider(provider_id="routers", model_id="r")
    assert (await router.ainvoke(messages=[HumanMessage(content="Translate")])).content == "simple"
    values["helper_model"] = "judge2"
    assert (
        await router.ainvoke(messages=[HumanMessage(content="Translate again")])
    ).content == "simple"
    assert [call["model"] for call in calls] == ["judge", "simple", "judge2", "simple"]

    with pytest.raises(ValueError, match="cannot be a router child"):
        services.registry.resolve_router_decision(route={"provider_id": "routers", "model_id": "r"})


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("shared_state", [False, True])
async def test_transport_retries_without_reclassification(
    tmp_path, monkeypatch, stream, shared_state
):
    """Exercise real HTTP adapters and outer retries with one classifier decision"""
    config = ApiConfiguration(file=tmp_path / "apis.json")
    config._save_apis(
        data={
            "providers": [
                {
                    "id": "p",
                    "name": "P",
                    "type": "openai_compatible",
                    "base_url": "https://example.invalid/v1",
                    "requires_auth": False,
                    "models": [
                        {"id": name, "display_name": name, "context_window": 4096}
                        for name in ("strong", "simple", "judge")
                    ],
                }
            ]
        }
    )
    config.save_router(
        router_id="r",
        name="Automatic",
        routes=[
            {"provider_id": "p", "model_id": "strong"},
            {"provider_id": "p", "model_id": "simple"},
        ],
    )
    config.set_router_settings(router_id="r", mode="automatic")
    values = {"helper_provider": "p", "helper_model": "judge"}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    services = create_provider_services(
        configuration=config, settings=settings, definitions_directory=tmp_path / "definitions"
    )
    calls = []

    async def handle(request):
        """Fail the selected executor once and then provide a complete response"""
        body = json.loads(s=request.content)
        calls.append(body["model"])
        content = "simple"

        if body["model"] == "judge":
            content = "2"
        elif calls.count("simple") == 1:
            return httpx.Response(
                status_code=503, json={"error": {"message": "temporarily unavailable"}}
            )

        if body.get("stream"):
            chunk = {
                "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]
            }
            return httpx.Response(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                text=f"data: {json.dumps(obj=chunk)}\n\ndata: [DONE]\n\n",
            )

        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ]
            },
        )

    original = BaseProvider._http_client_kwargs

    def client_kwargs(self, dynamic_timeout):
        """Attach a deterministic HTTP transport to real provider requests"""
        result = original(self, dynamic_timeout=dynamic_timeout)
        result["transport"] = httpx.MockTransport(handler=handle)
        return result

    monkeypatch.setattr(BaseProvider, "_http_client_kwargs", client_kwargs)
    monkeypatch.setattr(
        "necli.infrastructure.providers._retry._backoff_delay", lambda attempt, exc: 0.0
    )
    router = services.registry.get_provider(provider_id="routers", model_id="r")
    conversation = ProviderModelConversation(
        selection=ModelSelection(provider_id="routers", model_id="r"),
        _provider=router,
        settings=settings,
    )
    state = None

    if shared_state:
        state = {}

    request = ModelRequest(messages=(), system_prompt="", stream=stream, routing_state=state)
    events = [event async for event in conversation.events(request=request)]
    assert isinstance(events[-1], Completed)
    assert events[-1].message.content == "simple"
    assert calls == ["judge", "simple", "simple"]

    if shared_state:
        events = [event async for event in conversation.events(request=request)]
        assert isinstance(events[-1], Completed)
        assert events[-1].message.content == "simple"
        assert calls == ["judge", "simple", "simple", "simple"]
