import asyncio
from functools import partial

import httpx
import pytest

from necli.infrastructure.providers import _retry
from necli.infrastructure.providers._retry import PermanentAPIError, with_throttle_retry
from necli.infrastructure.providers.base import BaseProvider


@pytest.mark.parametrize(argnames="status", argvalues=[400, 401, 403, 404, 422, 200])
def test_permanent_http_failure_is_not_retried(*, monkeypatch, status):
    """Reject permanent HTTP errors and HTML responses without consuming retry attempts"""
    requests = []

    def respond(request):
        """Record one HTTP request and return the configured permanent failure"""
        requests.append(request)

        if status == 200:
            return httpx.Response(status_code=status, headers={"content-type": "text/html"}, text="<html>Access denied</html>")

        return httpx.Response(status_code=status, json={"error": {"message": "The requested model is not available"}})

    provider = BaseProvider(model="vision")
    provider._api_url = "https://example.invalid/v1/chat/completions"
    monkeypatch.setattr(target=provider, name="_http_client_kwargs", value=lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=respond)})
    monkeypatch.setattr(target=_retry, name="_backoff_delay", value=lambda attempt, exc: 0.0)

    with pytest.raises(expected_exception=PermanentAPIError) as captured:
        asyncio.run(main=with_throttle_retry(coro_factory=partial(provider.ainvoke, messages=[])))

    assert len(requests) == 1

    if status == 200:
        assert str(object=captured.value) == "Provider API Error 200: server returned HTML instead of JSON/SSE; check base_url/path"
    else:
        assert f"API Error {status}" in str(object=captured.value)
        assert "The requested model is not available" in str(object=captured.value)


@pytest.mark.parametrize(argnames="status", argvalues=[402, 429, 500, 503])
def test_transient_http_failure_keeps_shared_retry_policy(*, monkeypatch, status):
    """Recover retryable HTTP statuses through the shared provider retry policy"""
    requests = []

    def respond(request):
        """Return one retryable failure followed by a completed JSON response"""
        requests.append(request)

        if len(requests) == 1:
            return httpx.Response(status_code=status, json={"error": {"message": "temporarily unavailable"}})

        return httpx.Response(status_code=200, json={"choices": [{"message": {"role": "assistant", "content": "Recovered"}, "finish_reason": "stop"}]})

    provider = BaseProvider(model="vision")
    provider._api_url = "https://example.invalid/v1/chat/completions"
    monkeypatch.setattr(target=provider, name="_http_client_kwargs", value=lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=respond)})
    monkeypatch.setattr(target=_retry, name="_backoff_delay", value=lambda attempt, exc: 0.0)
    result = asyncio.run(main=with_throttle_retry(coro_factory=partial(provider.ainvoke, messages=[])))
    assert result.content == "Recovered"
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
