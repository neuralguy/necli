import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from necli.core.models.provider_messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from necli.infrastructure.providers.anthropic import AnthropicProvider


@pytest.mark.parametrize("streaming", [False, True])
def test_empty_history_text_is_omitted_without_losing_empty_tool_results(monkeypatch, streaming):
    """Send valid native messages after a silent tool call and empty history entries"""
    provider = AnthropicProvider(model="claude-sonnet-5-5")
    provider._base_url = "https://example.test"
    provider._prompt_cache_enabled = True
    messages = [
        HumanMessage(content=""),
        HumanMessage(content=[{"type": "text", "text": ""}]),
        HumanMessage(content=["", {"type": "text", "text": ""}, {"type": "text", "text": "Run true"}]),
        AIMessage(content=""),
        AIMessage(content=[{"type": "text", "text": ""}]),
        AIMessage(content=["", {"type": "text", "text": ""}], tool_calls=[
            {"id": "call-silent", "name": "shell", "args": {"command": "true"}},
        ]),
        ToolMessage(content="", tool_call_id="call-silent"),
        BaseMessage(content=""),
    ]
    original = deepcopy(x=[message.content for message in messages])
    requests = []

    def handle(request):
        """Inspect the serialized request and return a native reply"""
        payload = json.loads(s=request.content)
        requests.append(payload)
        assert payload["messages"] == [
            {"role": "user", "content": [{"type": "text", "text": "Run true", "cache_control": {"type": "ephemeral"}}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "call-silent", "name": "shell", "input": {"command": "true"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-silent", "content": "", "cache_control": {"type": "ephemeral"}}]},
        ]

        if streaming:
            event = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Done"}}
            stop = {"type": "message_stop"}
            return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(obj=event)}\n\ndata: {json.dumps(obj=stop)}\n\n")

        return httpx.Response(status_code=200, json={"content": [{"type": "text", "text": "Done"}], "stop_reason": "end_turn"})

    monkeypatch.setattr(provider, "_http_client_kwargs", lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=handle)})

    async def invoke():
        """Exercise ordinary and streaming native invocation"""
        if streaming:
            return "".join([chunk.content async for chunk in provider.astream(messages=messages)])

        response = await provider.ainvoke(messages=messages)
        return response.content

    assert asyncio.run(main=invoke()) == "Done"
    assert len(requests) == 1
    assert [message.content for message in messages] == original


def test_empty_text_is_removed_without_dropping_images_or_visible_text():
    """Keep image-only user messages and meaningful assistant text intact"""
    provider = AnthropicProvider()
    _, messages = provider._convert_messages_anthropic(messages=[
        HumanMessage(content=[{"type": "text", "text": ""}, {"type": "image_url", "image_url": {"url": "https://example.test/image.png"}}]),
        AIMessage(content=["", {"type": "text", "text": ""}, "Answer"]),
    ])
    assert messages == [
        {"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://example.test/image.png"}}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Answer"}]},
    ]
