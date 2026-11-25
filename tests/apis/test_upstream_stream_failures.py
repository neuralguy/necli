import asyncio
from types import SimpleNamespace

import httpx
import pytest

from necli.core.models.streaming import ModelRetryScheduled
from necli.infrastructure.providers import _retry
from necli.infrastructure.providers._retry import (
    PermanentAPIError,
    StreamIncompleteError,
    stream_with_throttle_retry,
)
from necli.infrastructure.providers.base import BaseProvider


def _provider(*, monkeypatch, bodies):
    """Connect the real SSE parser to a repeatable sequence of HTTP responses"""
    requests = []

    def respond(request):
        """Record each attempt and repeat the last configured response"""
        body = bodies[min(len(requests), len(bodies) - 1)]
        requests.append(request)
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            text=body,
        )

    provider = BaseProvider(model="mock", streaming=True)
    provider._api_url = "https://example.invalid/v1/chat/completions"
    provider._provider_name = "mock"
    monkeypatch.setattr(
        target=provider,
        name="_http_client_kwargs",
        value=lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=respond)},
    )
    monkeypatch.setattr(
        target=_retry,
        name="_backoff_delay",
        value=lambda attempt, exc: 0.0,
    )
    return provider, requests


@pytest.mark.parametrize(
    "error_body",
    [
        'data: {"error":"upstream stream failed"}\n\n',
        'data: {"error":{"message":"Upstream stream failed: connection reset"}}\n\n',
        'event: error\ndata: {"message":"upstream stream failed","code":"upstream_error"}\n\n',
    ],
)
@pytest.mark.parametrize("partial", ["", 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'])
def test_upstream_stream_failure_retries_and_recovers(monkeypatch, error_body, partial):
    """Recover upstream failures with missing or symbolic status through shared retries"""
    provider, requests = _provider(
        monkeypatch=monkeypatch,
        bodies=[
            partial + error_body,
            'data: {"choices":[{"delta":{"content":"RECOVERED"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
        ],
    )
    events = []

    def publish(*, event):
        """Record retry events emitted by the shared policy"""
        events.append(event)

    sink = SimpleNamespace(emit=publish)
    result = asyncio.run(main=stream_with_throttle_retry(
        astream_factory=lambda: provider.astream(messages=[]),
        on_chunk=lambda text: None,
        event_sink=sink,
    ))
    assert result.content == "RECOVERED"
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
    scheduled = [event for event in events if isinstance(event, ModelRetryScheduled)]
    assert len(scheduled) == 1
    assert scheduled[0].attempt == 1
    assert scheduled[0].total == 6
    assert isinstance(scheduled[0].error, StreamIncompleteError)


@pytest.mark.parametrize(argnames="retry_on_error", argvalues=[False, True])
@pytest.mark.parametrize(argnames="partial", argvalues=["", 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'])
@pytest.mark.parametrize(argnames="tools", argvalues=[False, True])
def test_missing_terminal_event_retries_and_recovers(monkeypatch, retry_on_error, partial, tools):
    """Recover incomplete SSE responses even when image fallback disables other retries"""
    interrupted = partial

    if tools:
        interrupted += 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call","function":{"name":"read","arguments":"{"}}]}}]}\n\n'

    provider, requests = _provider(
        monkeypatch=monkeypatch,
        bodies=[
            interrupted,
            'data: {"choices":[{"delta":{"content":"RECOVERED"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
        ],
    )
    events = []
    published = []

    def publish(*, event):
        """Collect the visible retry lifecycle"""
        events.append(event)

    result = asyncio.run(main=stream_with_throttle_retry(
        astream_factory=lambda: provider.astream(messages=[]),
        on_chunk=lambda text: None,
        on_tool_chunk=published.append,
        event_sink=SimpleNamespace(emit=publish),
        retry_on_error=retry_on_error,
    ))
    assert result.content == "RECOVERED"
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
    assert result.tool_calls == []
    assert [tool for batch in published for tool in batch if tool.get("confirmed")] == []
    scheduled = [event for event in events if isinstance(event, ModelRetryScheduled)]
    assert len(scheduled) == 1
    assert isinstance(scheduled[0].error, StreamIncompleteError)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_upstream_message_does_not_override_permanent_status(monkeypatch, status):
    """Respect explicit permanent status even when the message mentions upstream failure"""
    provider, requests = _provider(
        monkeypatch=monkeypatch,
        bodies=[f'event: error\ndata: {{"message":"upstream stream failed","status":{status}}}\n\n'],
    )

    with pytest.raises(expected_exception=PermanentAPIError) as caught:
        asyncio.run(main=stream_with_throttle_retry(
            astream_factory=lambda: provider.astream(messages=[]), on_chunk=lambda text: None,
        ))

    assert str(caught.value) == "mock stream error: upstream stream failed"
    assert len(requests) == 1


def test_unknown_sse_error_remains_permanent(monkeypatch):
    """Do not retry unclassified provider errors without a numeric status"""
    provider, requests = _provider(
        monkeypatch=monkeypatch, bodies=['data: {"error":{"message":"invalid model"}}\n\n'],
    )

    with pytest.raises(expected_exception=PermanentAPIError) as caught:
        asyncio.run(main=stream_with_throttle_retry(
            astream_factory=lambda: provider.astream(messages=[]), on_chunk=lambda text: None,
        ))

    assert str(caught.value) == "mock stream error: invalid model"
    assert len(requests) == 1


@pytest.mark.parametrize(argnames="retry_on_error", argvalues=[False, True])
def test_upstream_failure_stops_after_shared_retry_budget(monkeypatch, retry_on_error):
    """Propagate a persistent upstream failure after the bounded retry budget"""
    provider, requests = _provider(
        monkeypatch=monkeypatch,
        bodies=['data: {"error":"upstream stream failed"}\n\n'],
    )

    with pytest.raises(expected_exception=StreamIncompleteError) as caught:
        asyncio.run(main=stream_with_throttle_retry(
            astream_factory=lambda: provider.astream(messages=[]), on_chunk=lambda text: None,
            retry_on_error=retry_on_error,
        ))

    assert str(caught.value) == "mock stream error: upstream stream failed"
    assert len(requests) == 7


def test_upstream_failure_preserves_confirmed_tools_without_replay(monkeypatch):
    """Retain a released tool call without repeating its interrupted request"""
    provider, requests = _provider(
        monkeypatch=monkeypatch,
        bodies=[
            (
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"first","function":{"name":"read","arguments":"{}"}}]}}]}\n\n'
                'data: {"choices":[{"delta":{"tool_calls":[{"index":1,"id":"second","function":{"name":"read","arguments":"{"}}]}}]}\n\n'
                'data: {"error":"upstream stream failed"}\n\n'
            ),
        ],
    )
    published = []
    result = asyncio.run(main=stream_with_throttle_retry(
        astream_factory=lambda: provider.astream(messages=[]),
        on_chunk=lambda text: None,
        on_tool_chunk=published.append,
    ))
    assert len(requests) == 1
    assert result.tool_calls == [{"id": "first", "name": "read", "args": {}, "type": "tool_call"}]
    assert [tool["id"] for batch in published for tool in batch if tool.get("confirmed")] == ["first"]
    assert result.response_metadata["stream_incomplete"] is True
    assert result.response_metadata["stream_error"] == "mock stream error: upstream stream failed"
