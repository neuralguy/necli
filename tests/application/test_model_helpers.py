from __future__ import annotations

import asyncio

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_helpers import ModelHelperService
from necli.application.model_routes import ModelRoute
from necli.application.prompts.helpers import (
    IMAGE_DESCRIPTION_PROMPT,
    build_poke_prompt,
    build_recap_prompt,
)
from necli.core.models.streaming import Completed, Failed


class FakeGateway:
    """Record isolated model selections and requests"""

    def __init__(self, responses):
        """Initialize response queue and recorded calls"""
        self.responses = list(responses)
        self.calls = []

    def open(self, *, selection):
        """Return a conversation for the selected model"""
        gateway = self

        class Conversation:
            """Provide one deterministic terminal response"""

            async def invoke(self, *, request):
                """Record a request and return its next response"""
                gateway.calls.append((selection, request))
                response = gateway.responses.pop(0)

                if isinstance(response, Exception):
                    return Failed(error=response)

                if isinstance(response, Completed):
                    return response
                return Completed(message=None, metadata={"text": response})

        return Conversation()


class FakeRoutes:
    """Resolve helper routes for deterministic tests"""

    def effective_action_route(self, *, action, main_provider, main_model):
        """Return the configured route for the requested action."""
        return ModelRoute(provider_id="helper", model_id=action)

    def effective_route(self, *, kind, main_provider, main_model):
        """Return the configured auxiliary route"""
        return ModelRoute(provider_id="helper", model_id=kind)


def _service(responses):
    """Create a helper service with a fake gateway"""
    gateway = FakeGateway(responses=responses)
    session = ApiSession(provider_id="main", model_id="default", gateway=gateway)
    return ModelHelperService(
        session=session,
        routes=FakeRoutes(),
        diagnostics=NullDiagnosticSink(),
        read_images=lambda **kwargs: [],
        build_poke_prompt=build_poke_prompt,
        build_recap_prompt=build_recap_prompt,
        image_description_prompt=IMAGE_DESCRIPTION_PROMPT,
    ), gateway


def test_compression_uses_action_route_and_stream_options():
    """Assert action route, isolated streaming and generation option"""
    service, gateway = _service([" summary "])
    assert asyncio.run(service.compress_history("compress", "compact")) == ("summary", "compact")
    selection, request = gateway.calls[0]
    assert (selection.provider_id, selection.model_id) == ("helper", "compact")
    assert request.stream is True
    assert request.generation_options == {"max_tokens": 16384}
    assert request.bill_usage is True


def test_compression_falls_back_to_main_model():
    """Assert helper failure retries on the main model"""
    service, gateway = _service([RuntimeError("helper down"), "summary"])
    assert asyncio.run(service.compress_history("compress", "compact")) == ("summary", "default")
    assert [(selection.provider_id, selection.model_id) for selection, _ in gateway.calls] == [
        ("helper", "compact"),
        ("main", "default"),
    ]


def test_poke_extracts_emotion_and_limits_generation():
    """Assert emotion extraction, response text, and token limit"""
    service, gateway = _service(["[happy]Hello"])
    assert asyncio.run(service.poke("hello")) == ("happy", "Hello")
    assert gateway.calls[0][1].generation_options == {"max_tokens": 500}


def test_poke_passes_retry_sink_to_model_request():
    """Keep retry notifications scoped to the mascot request"""
    service, gateway = _service(["response"])
    sink = object()
    asyncio.run(service.poke(question="hello", event_sink=sink))
    assert gateway.calls[0][1].event_sink is sink


def test_poke_one_bounded_tool_round_and_isolated_history(tmp_path):
    from necli.bootstrap.tool_registry import create_builtin_tool_registry
    from necli.core.models.tools import ToolResult
    from necli.core.models.provider_messages import HumanMessage

    calls = [{"id": str(i), "name": name, "args": {"path": "x"}} for i, name in enumerate(
        ["read", "grep", "web_fetch", "web_search", "create_file", "read"]
    )]
    service, gateway = _service([Completed(message=None, metadata={"text": "", "tool_calls": calls}), "[wink]done"])
    registry = create_builtin_tool_registry()
    class Catalog:
        def descriptors(self, *, mode):
            return [registry.get(name=name).descriptor for name in registry.names()]
    class Executor:
        def __init__(self):
            self.calls = []
        async def execute(self, *, call, working_directory):
            self.calls.append(call)
            if call.tool_name == "grep":
                raise ValueError("broken")
            return ToolResult(name=call.tool_name, status="error", output="missing", exit_code=2)
    executor = Executor()
    service.configure_poke_tools(catalog=Catalog(), executor=executor, working_directory=tmp_path)
    service._session.messages.append(HumanMessage(content="main"))
    sink = object()
    assert asyncio.run(service.poke("question", event_sink=sink)) == ("wink", "done")
    first, second = [request for _, request in gateway.calls]
    assert {t["function"]["name"] for t in first.metadata["provider_tools"]} == {"read", "grep", "shell", "web_fetch", "web_search"}
    assert not second.metadata["provider_tools"]
    assert second.event_sink is sink
    assert len(executor.calls) == 4
    results = second.native_messages[2:]
    assert [m.tool_call_id for m in results] == [str(i) for i in range(6)]
    assert "missing" in results[0].content and "exit=2" in results[0].content
    assert "ValueError: broken" in results[1].content
    assert "not available" in results[4].content and "five" in results[5].content
    assert len(service._session.messages) == 1 and service._session.messages[0].content == "main"


def test_poke_rejects_unsolicited_final_tool_calls(tmp_path):
    import pytest
    from necli.bootstrap.tool_registry import create_builtin_tool_registry
    registry = create_builtin_tool_registry()
    class Catalog:
        def descriptors(self, *, mode):
            return [registry.get(name="read").descriptor]
    class Executor:
        async def execute(self, *, call, working_directory):
            raise RuntimeError("failed")
    response = Completed(message=None, metadata={"tool_calls": [{"name": "read", "args": {}, "id": "1"}]})
    service, gateway = _service([response, response])
    service.configure_poke_tools(catalog=Catalog(), executor=Executor(), working_directory=tmp_path)
    with pytest.raises(RuntimeError, match="additional tool calls"):
        asyncio.run(service.poke("question"))
    assert len(gateway.calls) == 2


def test_insights_retries_without_rejected_schema():
    """Assert a structured-output rejection retries without response format"""
    service, gateway = _service([RuntimeError("response_format unsupported"), "{}"])
    assert asyncio.run(service.insights("analyze", {"type": "object"})) == "{}"
    assert gateway.calls[0][1].generation_options == {
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "insights_analysis",
                "strict": True,
                "schema": {"type": "object"},
            },
        }
    }
    assert gateway.calls[1][1].generation_options == {}


def test_image_description_skips_unreadable_images(tmp_path):
    """Return the established result when no input image is readable"""
    service, gateway = _service([])
    result = asyncio.run(service.describe_images([str(tmp_path / "missing.png")]))
    assert result == "[No readable images were available for description.]"
    assert gateway.calls == []
