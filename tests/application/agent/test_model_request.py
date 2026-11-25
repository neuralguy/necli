import asyncio

from necli.application.agent.loop_kernel import (
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
)
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ImageInput, ModelRequest
from necli.core.models.streaming import Completed, Failed, TextDelta
from necli.core.models.tools import ToolCall, ToolResult


class ScriptedConversation:
    """Record canonical requests and yield scripted responses"""

    def __init__(self, events):
        """Store event scripts in request order"""
        self.scripts = list(events)
        self.requests = []

    async def events(self, *, request):
        """Record a request and yield its event script"""
        self.requests.append(request)

        for event in self.scripts.pop(0):
            yield event


class ToolExecutor:
    """Return successful results for typed tool calls"""

    def __init__(self):
        """Initialize executed-call tracking"""
        self.calls = []

    async def execute(self, *, calls):
        """Record calls and return matching results"""
        self.calls.extend(calls)
        return [
            ToolResult(name=call.tool_name, status="ok", output="ok", source_call_id=call.id)
            for call in calls
        ]


class ToolConversation:
    """Record model and tool message operations"""

    def __init__(self):
        """Initialize operation history"""
        self.operations = []

    def append_assistant(self, *, response):
        """Record assistant response insertion"""
        self.operations.append(response)

    def append_tool_results(self, *, native_calls, results, calls):
        """Record tool result insertion"""
        self.operations.append(results)


class ToolPolicy:
    """Continue after responses that contain tool calls"""

    def before_request(self, *, iteration):
        """Allow each request"""
        return None

    def should_continue(self, *, response, calls):
        """Continue only for tool calls"""
        return bool(calls)

    def after_tools(self, *, response, calls, results):
        """Continue after the tool results are appended"""
        return None


def test_adapter_preserves_request_fields_and_tool_followup():
    """Check canonical state survives a tool round in the shared loop"""
    tool_call = ToolCall(
        command="echo ok", tool_name="shell", args={"command": "echo ok"}, id="tool-1"
    )
    first = Completed(message=ModelMessage(role="assistant", content="", tool_calls=(tool_call,)))
    second = Completed(message=ModelMessage(role="assistant", content="done"))
    request = ModelRequest(
        messages=(),
        system_prompt="system",
        images=(ImageInput(path="/image.png"),),
        tool_results=({"call_id": "tool-1", "output": "ok"},),
        extras={"mode": "agent"},
        background_notifications=({"job": "finished"},),
        persist_text="persisted",
        metadata={"autoprune": {"messages": 2}},
        stream=False,
    )
    source = ScriptedConversation([[first], [second]])
    adapter = CanonicalModelRequestAdapter(conversation=source, canonical_request=request)
    executor = ToolExecutor()
    conversation = ToolConversation()
    profile = RunProfile(
        name="main",
        model=adapter,
        executor=executor,
        policy=ToolPolicy(),
        conversation=conversation,
    )

    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=2),
        )
    )

    assert outcome.response.content == "done"
    assert [captured.images for captured in source.requests] == [request.images, request.images]
    assert all(captured.tool_results == request.tool_results for captured in source.requests)
    assert all(captured.extras == request.extras for captured in source.requests)
    assert all(
        captured.background_notifications == request.background_notifications
        for captured in source.requests
    )
    assert all(captured.persist_text == request.persist_text for captured in source.requests)
    assert all(captured.system_prompt == "system" for captured in source.requests)
    assert all(captured.metadata == request.metadata for captured in source.requests)
    assert all(captured.stream is False for captured in source.requests)
    assert executor.calls[0].id == "tool-1"
    assert conversation.operations[1][0].source_call_id == "tool-1"


def test_adapter_streams_text_and_propagates_failures():
    """Check headless chunk callbacks and original failed-event exceptions"""
    source = ScriptedConversation(
        [
            [
                TextDelta(text="part"),
                Completed(message=ModelMessage(role="assistant", content="part")),
            ]
        ]
    )
    chunks = []
    adapter = CanonicalModelRequestAdapter(
        conversation=source,
        canonical_request=ModelRequest(messages=(), system_prompt=""),
        on_chunk=chunks.append,
    )
    result = asyncio.run(adapter.request(schemas=[], iteration=1))
    assert isinstance(result, AIMessage)
    assert chunks == ["part"]
    assert source.requests[0].stream is True

    error = RuntimeError("model failure")
    failed = CanonicalModelRequestAdapter(
        conversation=ScriptedConversation([[Failed(error=error)]]),
        canonical_request=ModelRequest(messages=(), system_prompt=""),
    )

    try:
        asyncio.run(failed.request(schemas=[], iteration=1))
    except RuntimeError as raised:
        assert raised is error
    else:
        raise AssertionError("original model error did not propagate")
