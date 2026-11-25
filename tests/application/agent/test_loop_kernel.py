import asyncio

from necli.application.agent.loop_kernel import (
    LoopStop,
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
    request_stream,
)
from necli.core.models.agent import TokenUsage
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import (
    Completed,
    Failed,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageUpdate,
)
from necli.core.models.tools import ToolCall, ToolResult


class FakeModel:
    """Return scripted assistant responses"""

    def __init__(self, responses: list[AIMessage]) -> None:
        """Store responses in request order"""
        self.responses = responses

    async def request(self, *, schemas: list[dict], iteration: int) -> AIMessage:
        """Return the response for the requested iteration"""
        return self.responses.pop(0)


class FakeExecutor:
    """Record calls and provide successful results"""

    def __init__(self) -> None:
        """Initialize recorded tool calls"""
        self.calls: list[ToolCall] = []

    async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
        """Record calls and return results in their original order"""
        self.calls.extend(calls)
        return [
            ToolResult(name=call.tool_name, status="ok", output="ok", source_call_id=call.id)
            for call in calls
        ]


class FakeConversation:
    """Record assistant and tool history operations"""

    def __init__(self) -> None:
        """Initialize operation history"""
        self.operations: list[str] = []

    def append_assistant(self, *, response: AIMessage) -> None:
        """Record an assistant message append"""
        self.operations.append("assistant")

    def append_tool_results(
        self, *, native_calls: list[dict], results: list[ToolResult], calls: list[ToolCall]
    ) -> None:
        """Record formatted tool result appends"""
        self.operations.append("tools")


class ContinueOnCalls:
    """Continue only when calls exist"""

    def __init__(self, *, stop_after_tools: bool = False, events: list | None = None) -> None:
        """Store optional stop behavior and execution event capture"""
        self.stop_after_tools = stop_after_tools
        self.events = events

    def before_request(self, *, iteration: int):
        """Allow every request"""
        return None

    def should_continue(self, *, response: AIMessage, calls: list[ToolCall]) -> bool:
        """Report whether the response contains executable calls"""
        return bool(calls)

    def after_tools(self, *, response: AIMessage, calls: list[ToolCall], results: list[ToolResult]):
        """Record the appended tool round and optionally stop"""
        if self.events is not None:
            self.events.append(("policy", response, calls, results))

        if self.stop_after_tools:
            return LoopStop(reason="policy_stop")

        return None


class FakeEventConversation:
    """Yield canonical events and record iterator closure"""

    def __init__(self, events) -> None:
        """Store the event sequence"""
        self.scripted_events = events
        self.closed = False
        self.request = None

    async def events(self, *, request: ModelRequest):
        """Yield scripted events and track finalization"""
        self.request = request

        try:
            for event in self.scripted_events:
                yield event
        finally:
            self.closed = True


class StreamModel:
    """Return a canonical response adapter result through the worker request port"""

    def __init__(self, response: AIMessage) -> None:
        """Store one adapted response"""
        self.response = response

    async def request(self, *, schemas: list[dict], iteration: int) -> AIMessage:
        """Return the canonical response in the existing loop contract"""
        return self.response


def test_loop_returns_completion_with_iteration_count() -> None:
    """Check a final response completes after one request"""
    model = FakeModel([AIMessage(content="done")])
    executor = FakeExecutor()
    conversation = FakeConversation()
    profile = RunProfile(
        name="test",
        model=model,
        executor=executor,
        policy=ContinueOnCalls(),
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
    assert outcome.iterations == 1
    assert outcome.stop_reason == "complete"
    assert conversation.operations == ["assistant"]


def test_loop_reports_budget_exhaustion() -> None:
    """Check tool rounds exhaust the budget with explicit outcome data"""
    native = {"id": "call-1", "name": "shell", "args": {"command": "git status"}}
    model = FakeModel(
        [
            AIMessage(content="work", tool_calls=[native]),
            AIMessage(content="again", tool_calls=[native]),
        ]
    )
    executor = FakeExecutor()
    conversation = FakeConversation()
    profile = RunProfile(
        name="test",
        model=model,
        executor=executor,
        policy=ContinueOnCalls(),
        conversation=conversation,
    )
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=2),
        )
    )
    assert outcome.iterations == 2
    assert outcome.stop_reason == "budget"
    assert len(executor.calls) == 2
    assert executor.calls[0].id == "call-1"
    assert conversation.operations == ["assistant", "tools", "assistant", "tools"]


def test_loop_returns_empty_outcome_for_zero_budget() -> None:
    """Check zero budget returns a valid outcome with no requests"""
    profile = RunProfile(
        name="test",
        model=FakeModel([]),
        executor=FakeExecutor(),
        policy=ContinueOnCalls(),
        conversation=FakeConversation(),
    )
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=0),
        )
    )
    assert outcome.response.content == ""
    assert outcome.iterations == 0
    assert outcome.stop_reason == "budget"


def test_after_tools_runs_after_appended_results_and_stops_before_next_request() -> None:
    """Check tool hook identity, operation order, and stop outcome"""
    native = {"id": "call-1", "name": "shell", "args": {"command": "git status"}}
    response = AIMessage(content="work", tool_calls=[native])
    events = []
    unexpected = AIMessage(content="unexpected")
    model = FakeModel([response, unexpected])
    executor = FakeExecutor()
    conversation = FakeConversation()
    policy = ContinueOnCalls(stop_after_tools=True, events=events)

    async def execute(*, calls):
        events.append(("execute", calls))
        return [
            ToolResult(name=call.tool_name, status="ok", output="ok", source_call_id=call.id)
            for call in calls
        ]

    executor.execute = execute
    original_append = conversation.append_assistant

    def append_assistant(*, response):
        events.append(("assistant", response))
        original_append(response=response)

    conversation.append_assistant = append_assistant
    original_append_results = conversation.append_tool_results

    def append_tool_results(*, native_calls, results, calls):
        events.append(("append", results))
        original_append_results(native_calls=native_calls, results=results, calls=calls)

    conversation.append_tool_results = append_tool_results
    profile = RunProfile(
        name="test", model=model, executor=executor, policy=policy, conversation=conversation
    )
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=2),
        )
    )

    _kind, executed_calls = events[1]
    hook_kind, hook_response, hook_calls, hook_results = events[3]
    assert [event[0] for event in events] == ["assistant", "execute", "append", "policy"]
    assert hook_kind == "policy"
    assert hook_response is response
    assert hook_calls is executed_calls
    assert hook_results is events[2][1]
    assert outcome.response is response
    assert outcome.iterations == 1
    assert outcome.stop_reason == "policy_stop"
    assert model.responses == [unexpected]


def test_after_tools_none_continues_and_executor_error_skips_hook() -> None:
    """Check neutral continuation and that failed execution never reaches the hook"""
    native = {"id": "call-1", "name": "shell", "args": {"command": "git status"}}
    response = AIMessage(content="work", tool_calls=[native])
    model = FakeModel([response, AIMessage(content="done")])
    policy = ContinueOnCalls()
    profile = RunProfile(
        name="test",
        model=model,
        executor=FakeExecutor(),
        policy=policy,
        conversation=FakeConversation(),
    )
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=2),
        )
    )
    assert outcome.response.content == "done"
    assert outcome.iterations == 2

    class FailingExecutor:
        """Fail a tool batch before results are appended"""

        async def execute(self, *, calls):
            """Raise the original execution error"""
            raise RuntimeError("executor failure")

    events = []
    failing_policy = ContinueOnCalls(events=events)
    failing_profile = RunProfile(
        name="test",
        model=FakeModel([response]),
        executor=FailingExecutor(),
        policy=failing_policy,
        conversation=FakeConversation(),
    )

    try:
        asyncio.run(
            ModelToolLoop().run(
                profile=failing_profile,
                catalog=ToolCatalogView(get_schemas=list),
                budget=RunBudget(max_iterations=1),
            )
        )
    except RuntimeError as error:
        assert str(error) == "executor failure"
    else:
        raise AssertionError("executor error did not propagate")

    assert events == []


def test_stream_response_uses_shared_tool_execution() -> None:
    """Check one adapted canonical tool response executes once in the shared loop"""
    call = ToolCall(command="echo x", tool_name="shell", args={"command": "echo x"}, id="native-id")
    source = FakeEventConversation(
        [Completed(message=ModelMessage(role="assistant", content="", tool_calls=(call,)))]
    )
    adapted = asyncio.run(
        request_stream(conversation=source, request=ModelRequest(messages=(), system_prompt=""))
    )
    executor = FakeExecutor()
    conversation = FakeConversation()
    profile = RunProfile(
        name="stream",
        model=StreamModel(adapted.response),
        executor=executor,
        policy=ContinueOnCalls(),
        conversation=conversation,
    )
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=1),
        )
    )
    assert outcome.stop_reason == "budget"
    assert len(executor.calls) == 1
    assert executor.calls[0].id == "native-id"


def test_stream_request_preserves_events_and_tool_identity() -> None:
    """Check canonical events, metadata, and call identity reach consumers"""
    call = ToolCall(command="echo x", tool_name="shell", args={"command": "echo x"}, id="native-id")
    message = ModelMessage(role="assistant", content="ok", tool_calls=(call,))
    usage = TokenUsage(input_tokens=4, output_tokens=3, cache_read_tokens=1)
    events = [
        TextDelta(text="o"),
        ReasoningDelta(text="think"),
        ToolCallDelta(index=0, id="native-id", name="shell", args_chunk='{"command":"echo x"}'),
        UsageUpdate(usage=usage),
        Completed(
            message=message, stop_reason="tool_calls", usage=usage, metadata={"autoprune": True}
        ),
    ]
    source = FakeEventConversation(events)
    seen = []
    result = asyncio.run(
        request_stream(
            conversation=source,
            request=ModelRequest(messages=(), system_prompt="sys"),
            on_event=lambda *, event: seen.append(event),
        )
    )
    assert seen == events
    assert source.closed
    assert result.response.tool_calls == [
        {"id": "native-id", "name": "shell", "args": {"command": "echo x"}}
    ]
    assert result.response.usage_metadata == {
        "input_tokens": 4,
        "output_tokens": 3,
        "cache_read_tokens": 1,
    }
    assert result.response.response_metadata == {"autoprune": True}
    assert result.response.usage_metadata == {
        "input_tokens": 4,
        "output_tokens": 3,
        "cache_read_tokens": 1,
    }


def test_stream_request_reports_failed_and_incomplete() -> None:
    """Check failed and missing completion events have explicit outcomes"""
    error = RuntimeError("transport")
    failed_source = FakeEventConversation([Failed(error=error)])
    failed = asyncio.run(
        request_stream(
            conversation=failed_source, request=ModelRequest(messages=(), system_prompt="")
        )
    )
    incomplete_source = FakeEventConversation([TextDelta(text="partial")])
    incomplete = asyncio.run(
        request_stream(
            conversation=incomplete_source, request=ModelRequest(messages=(), system_prompt="")
        )
    )
    assert failed.stop.reason == "failed"
    assert failed.stop.error is error
    assert incomplete.stop.reason == "incomplete"
    assert failed_source.closed
    assert incomplete_source.closed


def test_stream_request_closes_on_early_stop_and_errors() -> None:
    """Check early stop, callback error, and cancellation close the event iterator"""
    request = ModelRequest(messages=(), system_prompt="")
    stopped_source = FakeEventConversation(
        [
            TextDelta(text="partial"),
            Completed(message=ModelMessage(role="assistant", content="done")),
        ]
    )
    stopped = asyncio.run(
        request_stream(
            conversation=stopped_source, request=request, on_event=lambda *, event: False
        )
    )
    assert stopped.stop.reason == "consumer_stopped"
    assert stopped_source.closed
    callback_source = FakeEventConversation([TextDelta(text="x")])

    def fail_callback(*, event):
        raise ValueError("callback")

    try:
        asyncio.run(
            request_stream(conversation=callback_source, request=request, on_event=fail_callback)
        )
    except ValueError as error:
        assert str(error) == "callback"
    else:
        raise AssertionError("callback exception did not propagate")

    assert callback_source.closed
    cancel_source = FakeEventConversation([TextDelta(text="x")])

    async def wait_for_cancel(*, event):
        await asyncio.Event().wait()

    async def cancel_request():
        task = asyncio.create_task(
            request_stream(conversation=cancel_source, request=request, on_event=wait_for_cancel)
        )
        await asyncio.sleep(0)
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            return

        raise AssertionError("cancellation did not propagate")

    asyncio.run(cancel_request())
    assert cancel_source.closed
