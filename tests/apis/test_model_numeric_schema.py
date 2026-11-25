import asyncio
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from necli.application.tools.model_schemas import model_tool_schemas
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, AIMessageChunk
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.router_provider import RouterProvider
from necli.infrastructure.providers.tool_schemas import _to_strict_tool, _tools_for_model
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize


@pytest.fixture
def tools():
    """Provide nested numeric constraints and data that must stay intact"""
    return [{"type": "function", "function": {"name": "sample", "parameters": {
        "type": "object", "properties": {
            "minimum": {"type": "integer", "minimum": 1, "maximum": 10, "multipleOf": 2},
            "nested": {"type": "array", "minItems": 2, "maxItems": 5, "uniqueItems": True, "items": {"anyOf": [
                {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 9},
                {"const": {"minimum": 4}},
            ]}},
            "text": {"type": "string", "minLength": 1, "maxLength": 10},
            "allowed": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "effort": {"type": ["string", "null"], "enum": ["default", "low", None]},
        }, "required": ["minimum"], "additionalProperties": False,
    }}}]


@pytest.mark.parametrize("model", ["claude-opus-4-6", "anthropic/claude-sonnet-4", "claude-3-5-haiku", "claude-fable-5", "claude-mythos-5", "us.anthropic.claude-opus-4-6-v1:0"])
def test_claude_families_remove_numeric_schema_constraints(model, tools):
    """Remove bounds recursively without changing property names or data"""
    original = deepcopy(x=tools)
    schema = _tools_for_model(tools=tools, model=model)[0]["function"]["parameters"]
    assert schema["properties"]["minimum"] == {"type": "integer"}
    assert schema["properties"]["text"] == {"type": "string"}
    assert schema["properties"]["allowed"]["minItems"] == 1
    assert schema["properties"]["effort"] == {"type": ["string", "null"], "enum": ["default", "low", None]}
    assert set(schema["properties"]["nested"]) == {"type", "items"}
    assert schema["properties"]["nested"]["items"]["anyOf"] == [
        {"type": "number"}, {"const": {"minimum": 4}},
    ]
    assert tools == original


def test_builtin_tools_use_non_strict_original_optional_parameters():
    """Verify the complete built-in catalog avoids strict union complexity"""
    tools = model_tool_schemas(descriptors=create_builtin_tool_registry().all_descriptors())
    projected = _tools_for_model(tools=tools, model="anthropic/claude-sonnet-4")
    assert len(projected) == len(tools)

    for original, sent in zip(tools, projected, strict=True):
        assert sent["function"]["strict"] is False
        assert sent["function"]["parameters"].get("required", []) == original["function"]["parameters"].get("required", [])


@pytest.mark.parametrize("keyword", ["oneOf", "allOf", "anyOf"])
def test_claude_root_conditions_remain_in_local_schema(keyword, tools):
    """Keep local root conditions and nested unions out of root projection changes"""
    canonical = tools[0]["function"]["parameters"]
    canonical[keyword] = [{"required": ["text"]}]
    projected = _tools_for_model(tools=tools, model="claude-opus-4")[0]["function"]["parameters"]
    assert {"oneOf", "allOf", "anyOf"}.isdisjoint(projected)
    assert projected["properties"]["nested"]["items"]["anyOf"] == [
        {"type": "number"}, {"const": {"minimum": 4}},
    ]
    assert canonical[keyword] == [{"required": ["text"]}]
    assert not Draft202012Validator(schema=canonical).is_valid(instance={"minimum": 2})
    assert Draft202012Validator(schema=canonical).is_valid(instance={"minimum": 2, "text": "ok"})
    assert Draft202012Validator(schema=projected).is_valid(instance={"minimum": 2})


def test_other_models_keep_numeric_constraints(tools):
    """Keep the complete schema for other model families"""
    expected = [_to_strict_tool(tool=tool) for tool in tools]
    assert _tools_for_model(tools=tools, model="openai/gpt-5") == expected
    assert _tools_for_model(tools=tools, model="composer-1") == expected
    assert _tools_for_model(tools=tools, model="other/opus-1") == expected


def test_original_constraints_remain_enforced(tools):
    """Reject invalid tool arguments using the unchanged canonical schema"""
    schema = tools[0]["function"]["parameters"]
    descriptor = ToolDescriptor(name="sample", description="Sample", category="test", input_schema=schema,
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT}), scheduling="serial", stream_phase="inline"))
    _tools_for_model(tools=tools, model="claude-opus-4")
    _, error = validate_and_normalize(tool_name="sample", args={"minimum": 0}, descriptor=descriptor)
    assert error == "Invalid arguments for sample at $.minimum: 0 is less than the minimum of 1"
    _, error = validate_and_normalize(tool_name="sample", args={"minimum": 2, "nested": [1, 2, 3, 4, 5, 6]}, descriptor=descriptor)
    assert error == "Invalid arguments for sample at $.nested: [1, 2, 3, 4, 5, 6] is too long"


@pytest.mark.parametrize("provider_class", [BaseProvider, AnthropicProvider])
@pytest.mark.parametrize("streaming", [False, True])
def test_provider_transmits_model_specific_schema(monkeypatch, provider_class, streaming, tools):
    """Inspect schemas sent by both wire formats and invocation modes"""
    provider = provider_class(model="anthropic/claude-sonnet-4")
    sent = []

    async def post(params):
        """Capture a non-streaming request"""
        sent.append(params)
        return AIMessage(content="ok")

    async def post_raw(params):
        """Capture a native non-streaming request"""
        sent.append(params)
        return {"content": [{"type": "text", "text": "ok"}]}

    async def stream(params):
        """Capture a streaming request"""
        sent.append(params)
        yield AIMessageChunk(content="ok")

    monkeypatch.setattr(provider, "_http_post", post)
    monkeypatch.setattr(provider, "_http_post_raw", post_raw, raising=False)
    monkeypatch.setattr(provider, "_astream_attempt", stream)
    monkeypatch.setattr(provider, "_astream_anthropic", stream, raising=False)

    async def invoke():
        """Run the selected request path"""
        if streaming:
            return [chunk async for chunk in provider.astream(messages=[], tools=tools)]

        return await provider.ainvoke(messages=[], tools=tools)

    asyncio.run(invoke())
    tool = sent[0]["tools"][0]

    if provider_class is AnthropicProvider:
        schema = tool["input_schema"]
    else:
        schema = tool["function"]["parameters"]

    assert schema["properties"]["minimum"] == {"type": "integer"}

    if provider_class is BaseProvider:
        assert tool["function"]["strict"] is False

    assert tools[0]["function"]["parameters"]["properties"]["minimum"]["minimum"] == 1


def test_router_fallback_adapts_each_route_independently(monkeypatch, tools):
    """A failed Claude route must not change the next model's request"""
    first = BaseProvider(model="claude-opus-4")
    second = BaseProvider(model="gpt-5")
    sent = []

    async def fail(params):
        """Record and reject the first route"""
        sent.append(params)
        raise RuntimeError("unavailable")

    async def succeed(params):
        """Record the fallback request"""
        sent.append(params)
        return AIMessage(content="ok")

    def resolve(*, provider_id, model_id, **kwargs):
        """Resolve the configured route"""
        return {"first": first, "second": second}[provider_id]

    monkeypatch.setattr(first, "_http_post", fail)
    monkeypatch.setattr(second, "_http_post", succeed)
    router = RouterProvider(router_id="r", route_resolver=resolve, routes=[
        {"provider_id": "first", "model_id": "claude-opus-4"},
        {"provider_id": "second", "model_id": "gpt-5"},
    ])
    result = asyncio.run(router.ainvoke(messages=[], tools=tools))
    assert result.content == "ok"
    assert sent[0]["tools"][0]["function"]["parameters"]["properties"]["minimum"] == {"type": "integer"}
    assert sent[0]["tools"][0]["function"]["strict"] is False
    assert sent[1]["tools"] == [_to_strict_tool(tool=tool) for tool in tools]
