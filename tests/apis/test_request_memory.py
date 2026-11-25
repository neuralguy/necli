import asyncio
import json
from unittest.mock import Mock

import httpx
import pytest

from necli.infrastructure.configuration import logger
from necli.infrastructure.providers import anthropic, base


@pytest.mark.parametrize(argnames="command,default", argvalues=[("cli", True), ("run", False), ("serve", False)])
def test_raw_logging_defaults_and_explicit_override(*, monkeypatch, command, default):
    """Keep interactive logging while allowing explicit control in unattended modes"""
    monkeypatch.setattr(target=logger.sys, name="argv", value=["program", command])
    monkeypatch.delenv(name="NECLI_LOG_API_RAW", raising=False)
    assert logger.api_raw_enabled() is default
    monkeypatch.setenv(name="NECLI_LOG_API_RAW", value="1")
    assert logger.api_raw_enabled() is True
    monkeypatch.setenv(name="NECLI_LOG_API_RAW", value="0")
    assert logger.api_raw_enabled() is False


def test_timeout_estimates_nested_history_without_json_serialization(*, monkeypatch):
    """Count large nested request content without constructing a serialized copy"""
    provider = base.BaseProvider(timeout=120)
    dumps = Mock(side_effect=AssertionError("unexpected serialization"))
    monkeypatch.setattr(target=base.json, name="dumps", value=dumps)
    assert provider._calc_timeout(params={"messages": [{"content": "x" * 200000}]}) == 220
    assert provider._calc_timeout(params={"messages": [{"content": [{"text": "x" * 400000}]}]}) == 300
    assert provider._calc_timeout(params={"messages": []}) == 120
    dumps.assert_not_called()


@pytest.mark.parametrize(argnames="protocol", argvalues=["openai", "anthropic"])
@pytest.mark.parametrize(argnames="enabled", argvalues=[False, True])
def test_stream_reconstruction_only_runs_for_enabled_raw_logging(*, monkeypatch, protocol, enabled):
    """Consume actual HTTP SSE parsing and gate only the diagnostic accumulator"""
    if protocol == "openai":
        module = base
        provider = base.BaseProvider()
        events = [{"choices": [{"index": 0, "delta": {"content": "answer"}, "finish_reason": "stop"}]}]
        finalizer_name = "finalize_openai_chat_stream"
        body = f"data: {json.dumps(obj=events[0])}\n\ndata: [DONE]\n\n"
    else:
        module = anthropic
        provider = anthropic.AnthropicProvider()
        provider._use_aiohttp = False
        events = [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer"}}, {"type": "message_stop"}]
        finalizer_name = "finalize_anthropic_stream"
        body = "".join(f"data: {json.dumps(obj=event)}\n\n" for event in events)

    finalizer = Mock(wraps=getattr(module, finalizer_name))
    monkeypatch.setattr(target=module, name=finalizer_name, value=finalizer)
    monkeypatch.setattr(target=module, name="api_raw_enabled", value=lambda: enabled)
    transport = httpx.MockTransport(handler=lambda request: httpx.Response(status_code=200, text=body, headers={"content-type": "text/event-stream"}))
    client_options = provider._http_client_kwargs
    monkeypatch.setattr(
        target=provider, name="_http_client_kwargs",
        value=lambda dynamic_timeout: {**client_options(dynamic_timeout=dynamic_timeout), "transport": transport},
    )
    monkeypatch.setattr(target=provider, name="_build_request_url", value=lambda: "http://localhost/messages")

    async def consume():
        """Exercise the provider stream parser to completion"""
        if protocol == "openai":
            return [chunk async for chunk in provider._astream_attempt(params={"messages": []})]

        return [chunk async for chunk in provider._astream_anthropic(params={"messages": []})]

    chunks = asyncio.run(main=consume())
    assert "".join(chunk.content for chunk in chunks) == "answer"
    assert chunks[-1].response_metadata["stream_complete"] is True

    if enabled:
        finalizer.assert_called_once_with(events=events)
    else:
        finalizer.assert_not_called()
