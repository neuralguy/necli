import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.loop_kernel import (
    LoopStop,
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
)
from necli.application.agent.stream_execution import StreamAwareExecutor
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.agent import TokenUsage
from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import HumanMessage
from necli.core.models.request import GenerationParameters, ImageInput, ModelRequest
from necli.core.models.streaming import Completed, Failed, TextDelta, ToolCallDelta, UsageUpdate
from necli.core.models.tools import ToolCall, ToolResult
from tests.application.agent.test_loop_kernel import FakeConversation


class ScriptedConversation:
    """Record canonical requests and finalize every scripted event iterator"""

    def __init__(self, *, scripts):
        """Store event scripts and initialize request and closure tracking"""
        self.scripts = scripts
        self.requests = []
        self.closed = []

    async def events(self, *, request):
        """Yield the current script and record closure even after cancellation"""
        index = len(self.requests)
        self.requests.append(request)

        try:
            for event in self.scripts[index]:
                if isinstance(event, BaseException):
                    raise event

                yield event
        finally:
            self.closed.append(index)


class RoundPolicy:
    """Continue tool rounds and stop immediately after appended fatal results"""

    def __init__(self):
        """Initialize completed tool-batch capture"""
        self.batches = []

    def before_request(self, *, iteration):
        """Allow the current model request"""
        return None

    def should_continue(self, *, response, calls):
        """Continue only when native calls need execution"""
        return bool(calls)

    def after_tools(self, *, response, calls, results):
        """Record the completed batch and stop without another request on fatal output"""
        self.batches.append(results)

        if any(result.fatal for result in results):
            return LoopStop(reason="fatal")

        return None


def make_context(*, tmp_path):
    """Build a silent context with an ordered recording event sink"""
    events = []
    context = AgentContext(
        working_dir=str(tmp_path),
        silent_console=True,
        event_handler=SimpleNamespace(emit=lambda event: events.append(event)),
    )
    context.tool_catalog = SimpleNamespace(descriptors=lambda *, mode: (), get=lambda *, name: None)
    context.diagnostics = NullDiagnosticSink()
    return context, events


def test_request_forwards_canonical_fields_and_completed_overrides_stale_metadata(tmp_path):
    """Check the canonical request passes through unchanged and Completed fields win over stale metadata"""
    context, events = make_context(tmp_path=tmp_path)
    call = ToolCall(
        command="echo done", tool_name="shell", args={"command": "echo done"}, id="native-id"
    )
    source = ScriptedConversation(
        scripts=[
            [
                TextDelta(text="partial"),
                UsageUpdate(usage=TokenUsage(input_tokens=90)),
                Completed(
                    message=ModelMessage(role="assistant", content="canonical", tool_calls=(call,)),
                    stop_reason="length",
                    usage=TokenUsage(input_tokens=7, output_tokens=3, cache_read_tokens=2),
                    metadata={
                        "text": "stale",
                        "finish_reason": "stop",
                        "stream_incomplete": False,
                        "reasoning_content": "reason",
                        "usage": {"cache_read_factor": 0.1},
                        "autoprune": {"messages": 2},
                    },
                ),
            ]
        ]
    )
    request = ModelRequest(
        messages=(ModelMessage(role="user", content="hello"),),
        system_prompt="system",
        images=(ImageInput(path="image.png"),),
        parameters=GenerationParameters(temperature=0.2, max_tokens=17, top_p=0.8),
        metadata={"request": "metadata"},
        tool_results=({"call_id": "old", "output": "result"},),
        extras="extra context",
        background_notifications=({"job": "finished"},),
        persist_text="persisted",
        native_messages=(HumanMessage(content="native"),),
        generation_options={"seed": 4},
        stream=False,
        bill_usage=False,
        event_sink=context.event_handler,
    )
    adapter = StreamRequestAdapter(
        canonical_request=request, conversation=source, model="sample", ctx=context
    )

    async def scenario():
        """Run the real stream adapter under its active tool context"""
        return await adapter.request(schemas=[], iteration=1)

    response = asyncio.run(scenario())
    assert source.requests == [request]
    assert source.requests[0].event_sink is request.event_sink
    assert source.requests[0].native_messages is request.native_messages
    assert source.closed == [0]
    assert response.content == "canonical"
    assert response.tool_calls == [
        {"id": "native-id", "name": "shell", "args": {"command": "echo done"}}
    ]
    assert response.response_metadata["text"] == "canonical"
    assert response.response_metadata["finish_reason"] == "length"
    assert response.response_metadata["stream_incomplete"] is False
    assert response.response_metadata["autoprune"] == {"messages": 2}
    assert response.usage_metadata == {
        "input_tokens": 7,
        "output_tokens": 3,
        "cache_read_tokens": 2,
        "cache_read_factor": 0.1,
    }
    visible_events = [event for event in events if isinstance(event, (StreamChunkReceived, ModelResponseReceived))]
    assert [event.text for event in visible_events] == ["partial", "canonical", "canonical"]
    assert isinstance(visible_events[-1], ModelResponseReceived)


def test_send_reports_empty_finish_reason_when_completion_has_none(tmp_path):
    """Check the send tuple reports an empty finish reason without an incomplete flag"""
    context, _events = make_context(tmp_path=tmp_path)
    source = ScriptedConversation(
        scripts=[
            [
                Completed(
                    message=ModelMessage(role="assistant", content="done"),
                    metadata={"finish_reason": None},
                )
            ]
        ]
    )
    adapter = StreamRequestAdapter(
        canonical_request=ModelRequest(messages=(), system_prompt=""),
        conversation=source,
        model="sample",
        ctx=context,
    )
    content, _inline_results, _inline_keys, _usage, _calls, _reasoning, finish_reason, incomplete = (
        asyncio.run(adapter.send())
    )
    assert content == "done"
    assert finish_reason == ""
    assert incomplete is False
    assert source.closed == [0]


@pytest.mark.parametrize("speculative", [False, True])
@pytest.mark.parametrize("fatal", [False, True])
def test_kernel_rounds_use_fresh_execution_state_and_stop_on_fatal(
    tmp_path, monkeypatch, speculative, fatal
):
    """Each tool round reads fresh adapter state and fatal tool results stop the kernel"""
    context, events = make_context(tmp_path=tmp_path)
    first = ToolCall(
        command="echo first", tool_name="shell", args={"command": "echo first"}, id="first"
    )
    remaining = ToolCall(
        command="echo remaining",
        tool_name="shell",
        args={"command": "echo remaining"},
        id="remaining",
    )
    second = ToolCall(
        command="echo first", tool_name="shell", args={"command": "echo first"}, id="second"
    )
    first_events = []

    if speculative:
        first_events.append(
            ToolCallDelta(index=0, id="first", name="shell", args_chunk='{"command":"echo first"}', confirmed=True)
        )

    first_events.append(
        Completed(
            message=ModelMessage(
                role="assistant", content="first round", tool_calls=(first, remaining)
            )
        )
    )
    source = ScriptedConversation(
        scripts=[
            first_events,
            [
                Completed(
                    message=ModelMessage(
                        role="assistant", content="second round", tool_calls=(second,)
                    )
                )
            ],
            [Completed(message=ModelMessage(role="assistant", content="done"))],
        ]
    )
    adapter = StreamRequestAdapter(
        canonical_request=ModelRequest(messages=(), system_prompt="system"),
        conversation=source,
        model="sample",
        ctx=context,
    )
    executions = []
    states = []

    async def execute(*, calls, event_handler=None, context=None):
        """Record actual call identities at the tool-batch boundary"""
        executions.extend(call.id for call in calls)
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output=call.command,
                source_call_id=call.id,
                fatal=fatal and call.id == "remaining",
            )
            for call in calls
        ]

    monkeypatch.setattr("necli.application.agent.stream.execute_and_show_async", execute)

    def current_state():
        """Read the adapter's current round state at execution time"""
        states.append(adapter.execution_state)
        return adapter.execution_state

    history = FakeConversation()
    policy = RoundPolicy()
    executor = StreamAwareExecutor(current_state=current_state, execute_batch=execute)
    profile = RunProfile(
        name="main", model=adapter, executor=executor, policy=policy, conversation=history
    )

    async def scenario():
        """Run the real shared model/tool lifecycle with native stream execution"""
        return await ModelToolLoop().run(
            profile=profile,
            catalog=ToolCatalogView(get_schemas=list),
            budget=RunBudget(max_iterations=3),
        )

    outcome = asyncio.run(scenario())

    if fatal:
        assert outcome.stop_reason == "fatal"
        assert executions == ["first", "remaining"]
        assert len(source.requests) == 1
        assert history.operations == ["assistant", "tools"]
    else:
        assert outcome.response.content == "done"
        assert executions == ["first", "remaining", "second"]
        assert len(source.requests) == 3
        assert states[0] is not states[1]
        assert states[1].inline_results == []
        assert history.operations == ["assistant", "tools", "assistant", "tools", "assistant"]
        assert [result.source_call_id for result in policy.batches[1]] == ["second"]

    assert [result.source_call_id for result in policy.batches[0]] == ["first", "remaining"]
    assert source.closed == list(range(len(source.requests)))
    assert len([event for event in events if isinstance(event, ModelResponseReceived)]) == len(
        source.requests
    )


@pytest.mark.parametrize("failed_event", [False, True])
@pytest.mark.parametrize("failure", [RuntimeError("transport"), asyncio.CancelledError()])
def test_stream_failures_propagate_unchanged_and_close_iterator(tmp_path, failure, failed_event):
    """Transport errors and cancellation propagate by identity and close the iterator"""
    context, _events = make_context(tmp_path=tmp_path)
    terminal = failure

    if failed_event:
        terminal = Failed(error=failure)

    source = ScriptedConversation(scripts=[[TextDelta(text="partial"), terminal]])
    adapter = StreamRequestAdapter(
        canonical_request=ModelRequest(messages=(), system_prompt=""),
        conversation=source,
        model="sample",
        ctx=context,
    )

    async def scenario():
        """Check exception identity before the runner normalizes task cancellation"""
        with pytest.raises(type(failure)) as caught:
            await adapter.request(schemas=[], iteration=1)

        assert caught.value is failure
        assert source.closed == [0]

    asyncio.run(scenario())


def test_stream_failure_cancels_and_drains_active_speculative_tasks(tmp_path, monkeypatch):
    """A stream failure cancels running speculative tool tasks and awaits their finalizers"""
    context, _events = make_context(tmp_path=tmp_path)
    started = asyncio.Event()
    finalized = []
    failure = RuntimeError("stream failed during execution")

    class ActiveConversation:
        """Fail the stream while its real speculative tool task is active"""

        async def events(self, *, request):
            """Seal a native call and fail after its execution starts"""
            yield ToolCallDelta(
                index=0, id="pending", name="shell", args_chunk='{"command":"echo pending"}', confirmed=True
            )
            await asyncio.wait_for(fut=started.wait(), timeout=2)
            raise failure

    async def execute(*, calls, event_handler=None, context=None):
        """Block tool execution and record cancellation finalization"""
        started.set()

        try:
            await asyncio.Event().wait()
        finally:
            finalized.append(calls[0].id)

    monkeypatch.setattr("necli.application.agent.stream.execute_and_show_async", execute)
    adapter = StreamRequestAdapter(
        canonical_request=ModelRequest(messages=(), system_prompt=""),
        conversation=ActiveConversation(),
        model="sample",
        ctx=context,
    )

    async def scenario():
        """Run an active speculative stream and inspect remaining tasks on exit"""
        with pytest.raises(RuntimeError) as caught:
            await adapter.request(schemas=[], iteration=1)

        assert caught.value is failure
        assert finalized == ["pending"]
        assert not [task for task in asyncio.all_tasks() if task.get_name().startswith("spec-")]

    asyncio.run(scenario())
