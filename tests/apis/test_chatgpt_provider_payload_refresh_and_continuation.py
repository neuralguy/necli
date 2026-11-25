from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.providers.chatgpt import discovery, transport, usage
from necli.infrastructure.providers.custom import create_custom_provider
from necli.infrastructure.providers.model_gateway import _provider_defaults


@pytest.mark.parametrize("fast", [False, True])
@pytest.mark.parametrize("pro", [False, True])
@pytest.mark.parametrize("effort", ["", "low", "high"])
@pytest.mark.parametrize("kind", ["custom", "chatgpt"])
def test_provider_payload_translates_pro_fast_and_effort_modes(pro, effort, kind, fast):
    """Check configured modes and effort through provider factories and payload builders"""
    values = {"pro": pro, "fast": fast, "reasoning_effort": effort}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    options = _provider_defaults(settings=settings)
    definition = ApiProviderDefinition(
        id="sample", name="Sample", type=kind, base_url="https://example.invalid"
    )

    if kind == "custom":
        configuration = SimpleNamespace(get_api_credentials=lambda *, provider_id: [])
        provider = create_custom_provider(
            definition=definition, model_id="model", configuration=configuration, **options
        )
    else:
        provider = transport.create_chatgpt_provider(
            definition=definition, model_id="model", **options
        )

    payload = provider._build_params()

    if kind == "chatgpt":
        payload = provider._responses_payload(params=payload, stream=True)

    if fast:
        assert payload["service_tier"] == "priority"
    else:
        assert "service_tier" not in payload

    if pro:
        assert payload["reasoning"]["mode"] == "pro"
        assert "reasoning_effort" not in payload

        if effort:
            assert payload["reasoning"]["effort"] == effort
        else:
            assert "effort" not in payload["reasoning"]

    elif kind == "custom":
        assert "reasoning" not in payload

        if effort:
            assert payload["reasoning_effort"] == effort
        else:
            assert "reasoning_effort" not in payload

    elif effort:
        assert payload["reasoning"] == {"effort": effort, "summary": "auto"}
    else:
        assert "reasoning" not in payload


def test_discovery_refreshes_oauth_token_after_unauthorized_response(monkeypatch) -> None:
    """Assert bounded mock HTTP discovery requests a refreshed OAuth token"""
    requests = []
    refresh_states = []

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def get(self, **kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                return httpx.Response(status_code=401, request=httpx.Request("GET", kwargs["url"]))
            return httpx.Response(
                status_code=200,
                json={"models": [{"slug": "model", "display_name": "Model", "visibility": "list"}]},
                request=httpx.Request("GET", kwargs["url"]),
            )

    async def access(*, provider_id: str, force_refresh: bool = False):
        assert provider_id == "chatgpt"
        refresh_states.append(force_refresh)
        return ("refreshed-token" if force_refresh else "initial-token", "account")

    monkeypatch.setattr(discovery.httpx, "AsyncClient", Client)
    monkeypatch.setattr(discovery, "get_chatgpt_access", access)

    models = asyncio.run(
        discovery._fetch_chatgpt(provider_id="chatgpt", base_url="https://example.invalid", timeout=1, proxy="")
    )

    assert [item["id"] for item in models] == ["model"]
    assert refresh_states == [False, True]
    assert requests[-1]["headers"]["Authorization"] == "Bearer refreshed-token"


def test_usage_refresh_publishes_snapshot_to_subscribers(monkeypatch) -> None:
    """Assert refresh publishes the fetched snapshot to subscribed listeners and the cache"""
    usage.clear_chatgpt_usage_cache()
    published = []
    unsubscribe = usage.subscribe_chatgpt_usage(published.append)

    class Response:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {
                "rate_limit": {
                    "primary_window": {"limit_window_seconds": 604800, "used_percent": 21}
                }
            }

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def get(self, *args, **kwargs):
            return Response()

    async def access(*, provider_id: str, force_refresh: bool = False):
        assert provider_id == "chatgpt"
        return "token", "account"

    monkeypatch.setattr(usage.httpx, "AsyncClient", Client)
    monkeypatch.setattr(usage, "get_chatgpt_access", access)

    snapshot = asyncio.run(usage.refresh_chatgpt_usage(force=True))
    unsubscribe()

    assert snapshot is not None
    assert published == [snapshot]
    assert usage.get_cached_chatgpt_usage() == snapshot


def test_websocket_payload_continues_previous_response() -> None:
    """Assert continuation state is used for an eligible next Responses request"""
    provider = object.__new__(transport.ChatGPTProvider)
    provider._websocket_previous_response_id = "response-1"
    provider._websocket_previous_input = [{"type": "message", "role": "user"}]
    provider._websocket_previous_output = [{"type": "message", "role": "assistant"}]
    payload = {
        "input": [
            {"type": "message", "role": "user"},
            {"type": "message", "role": "assistant"},
            {"type": "message", "role": "user", "content": "next"},
        ],
        "model": "model",
        "stream": True,
    }
    provider._websocket_previous_properties = provider._websocket_properties(
        {**payload, "type": "response.create"}
    )

    continued = provider._websocket_payload(payload)

    assert continued["previous_response_id"] == "response-1"
    assert continued["input"] == [{"type": "message", "role": "user", "content": "next"}]
