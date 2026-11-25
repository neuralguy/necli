import asyncio
import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator

from necli.application.tools.model_schemas import model_tool_schemas
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.agent import ModelSelection
from necli.core.models.messages import ModelMessage
from necli.core.models.mode import AgentMode
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.tools.subagent import subagent_mode_schema


class Settings:
    """Supply default generation settings without persistence"""

    def get(self, *, key, default=None):
        """Return the caller's default setting"""
        return default


@pytest.mark.parametrize("provider_class", [BaseProvider, AnthropicProvider])
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("mode", [AgentMode.AGENT, AgentMode.SWARM])
def test_gateway_transmits_complete_claude_catalog_without_strict_unions(monkeypatch, provider_class, streaming, mode):
    """Exercise gateway, serialized HTTP and response parsing for the full catalog"""
    tools = model_tool_schemas(descriptors=create_builtin_tool_registry().all_descriptors())

    for tool in tools:
        if tool["function"]["name"] == "subagent":
            tool["function"]["parameters"] = subagent_mode_schema(mode=mode.value)

    original = deepcopy(x=tools)
    provider = provider_class(model="anthropic/claude-sonnet-4", streaming=streaming)
    provider._api_url = "https://example.test/chat/completions"
    requests = []

    def handle(request):
        """Capture serialized requests and return a protocol-specific response"""
        payload = json.loads(s=request.content)
        requests.append(payload)

        if provider_class is AnthropicProvider:
            if streaming:
                events = [
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer"}},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                    {"type": "message_stop"},
                ]
                body = "".join(f"data: {json.dumps(obj=event)}\n\n" for event in events)
                return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text=body)

            return httpx.Response(status_code=200, json={"content": [{"type": "text", "text": "answer"}], "stop_reason": "end_turn"})

        if streaming:
            event = {"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}]}
            return httpx.Response(status_code=200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(obj=event)}\n\ndata: [DONE]\n\n")

        return httpx.Response(status_code=200, json={"choices": [{"message": {"role": "assistant", "content": "answer"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(provider, "_http_client_kwargs", lambda dynamic_timeout: {"transport": httpx.MockTransport(handler=handle)})
    gateway = ProviderModelGateway(provider_factory=lambda **options: provider, settings=Settings())
    conversation = gateway.open(selection=ModelSelection(provider_id="coarena", model_id=provider.model, display_name="Claude"))
    result = asyncio.run(conversation.invoke(request=ModelRequest(
        messages=(ModelMessage(role="user", content="hello"),), system_prompt="", stream=streaming,
        retry_on_error=False, metadata={"provider_tools": tools},
    )))
    assert isinstance(result, Completed)
    assert result.message.content == "answer"
    assert len(requests) == 1
    assert len(requests[0]["tools"]) == len(tools)

    for canonical, sent in zip(tools, requests[0]["tools"], strict=True):
        if provider_class is AnthropicProvider:
            schema = sent["input_schema"]
        else:
            assert sent["function"]["strict"] is False
            schema = sent["function"]["parameters"]

        assert schema.get("required", []) == canonical["function"]["parameters"].get("required", [])
        assert {"oneOf", "allOf", "anyOf"}.isdisjoint(schema)
        Draft202012Validator.check_schema(schema=schema)

        if canonical["function"]["name"] == "subagent":
            if mode is AgentMode.AGENT:
                task_schema = schema
            else:
                task_schema = schema["properties"]["phases"]["items"]["properties"]["tasks"]["items"]

            assert task_schema["properties"]["effort"]["type"] == "string"
            assert task_schema["properties"]["effort"]["enum"] == ["default", "low", "medium", "high", "xhigh", "max"]
            assert "effort" not in task_schema["required"]

        if canonical["function"]["name"] == "finish":
            assert Draft202012Validator(schema=schema).is_valid(instance={})

    assert tools == original
