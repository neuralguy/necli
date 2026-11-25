import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.interactive_services import InteractiveServices
from necli.application.agent.loop_kernel import (
    ModelToolLoop,
    RunBudget,
    ToolCatalogView,
    finish_text,
)
from necli.application.agent.stream import LiveStream
from necli.application.agent.stream_execution import StreamExecutionState
from necli.application.history_mapper import _pending_native_tool_calls
from necli.core.models.agent_events import (
    NativeToolProgress,
    RoundProgressEvent,
    StreamLifecycleEvent,
)
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.request import ModelRequest
from necli.core.models.tools import ToolResult
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.finish import TOOL, execute_finish
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.stream_projection import StreamProjection
from tests.agent.explicit_services import MemoryCache, make_conversation
from tests.agent.subagents.helpers import control
from tests.agent.test_subagent_api import RecordingSink, make_runner


@pytest.mark.parametrize("args", [{}, {"text": None}, {"text": []}, {"text": "ok", "extra": True}])
def test_finish_requires_schema_valid_text(args):
    """Reject invalid completion arguments through the shared validator"""
    _, error = validate_and_normalize(tool_name="finish", args=args, descriptor=TOOL.descriptor)
    assert error is not None


@pytest.mark.parametrize("mode", list(AgentMode))
def test_finish_is_always_enabled(mode):
    """Expose completion even when persisted settings disable the tool"""
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    catalog = RegistryToolCatalog(registry=registry, settings=SimpleNamespace(get=lambda **kwargs: ["finish"]))
    assert catalog.descriptors(mode=mode)[0].name == "finish"


def test_completion_text_renders_as_one_assistant_block(monkeypatch):
    """Render explicit completion through the normal terminal response projection"""
    output = []
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.print_block", lambda *, renderable: output.append(renderable))
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_projection.print_block", lambda *, renderable: output.append(renderable))
    projection = SimpleNamespace(render_store=RenderStore(), context=None)
    stream = StreamProjection(projection=projection)
    stream.emit(event=StreamLifecycleEvent(kind="started"))
    stream.emit(event=StreamLifecycleEvent(kind="finished", text="Hello"))
    assert len(output) == 1
    assert [item.kind for item in projection.render_store.items] == ["assistant"]
    assert projection.render_store.items[0].payload["text"] == "Hello"


def test_finish_stream_hides_native_tool_progress():
    """Keep completion arguments in the protocol without displaying partial tool UI"""
    events = []
    context = SimpleNamespace(tool_catalog=SimpleNamespace(get=lambda **kwargs: TOOL.descriptor), event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)))
    stream = LiveStream(model="sample", ctx=context)
    stream.on_native_tool_update(chunks=[{"index": 0, "id": "end", "name": "finish", "args": '{"text":"Hel'}])
    stream.on_native_tool_update(chunks=[{"index": 0, "args": 'lo"}'}])
    assert stream._native_parser.calls[0].parsed_args() == {"text": "Hello"}
    assert not any(isinstance(event, NativeToolProgress) for event in events)
    assert not any(isinstance(event, RoundProgressEvent) and event.call for event in events)


def test_failed_finish_does_not_complete():
    """Ignore unsuccessful completion results"""
    assert finish_text(results=[ToolResult(name="finish", status="error", output="invalid")]) is None
    assert finish_text(results=[ToolResult(name="finish", status="ok", output="")]) == ""


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("chat", [False, True])
def test_turn_requires_finish_and_keeps_background_notifications(interactive, blocked, chat, monkeypatch):
    """Run text correction and explicit completion through the actual shared loop"""
    responses = [AIMessage(content="not final"), AIMessage(content="", tool_calls=[{"id": "end", "name": "finish", "args": {"text": "Final answer"}}])]
    if chat:
        responses = [AIMessage(content="Final answer")]
    else:
        responses.insert(0, AIMessage(content="", tool_calls=[{"id": "invalid-end", "name": "finish", "args": {}}]))

    if blocked:
        if chat:
            responses.append(AIMessage(content="Corrected answer"))
        else:
            responses.append(AIMessage(content="", tool_calls=[{"id": "retry-end", "name": "finish", "args": {"text": "Corrected answer"}}]))

    requests = []
    conversation = make_conversation()

    async def request(*, schemas, iteration):
        """Record request state and persist the scripted native response"""
        requests.append(adapter.canonical_request)
        response = responses.pop(0)
        conversation.session.messages.append(response)
        return response

    async def execute(*, calls, **kwargs):
        """Execute the actual completion handler"""
        results = []

        for call in calls:
            if "text" in call.args:
                results.append(execute_finish(call=call))
            else:
                results.append(ToolResult(name="finish", status="error", output="Missing text", source_call_id=call.id))

        return results

    adapter = SimpleNamespace(canonical_request=ModelRequest(messages=(), system_prompt=""), request=request, conversation=conversation, ctx=None, model="sample", session=None, execution_state=StreamExecutionState())
    context = SimpleNamespace(working_dir=".", step_tracker=SimpleNamespace(reset=Mock()), event_handler=Mock(), conversation=conversation, background_manager=SimpleNamespace(running=lambda: True), waiting_for_background=False, interrupted=False, api_session=None, tool_catalog=SimpleNamespace(get=lambda **kwargs: TOOL.descriptor), result_cache=MemoryCache())
    adapter.ctx = context
    background = SimpleNamespace(drain=Mock(return_value=[]))
    hook_results = [{}, {}]

    if blocked:
        hook_results = [{"blocked": True, "block_reason": "correct it"}, {}]

    hooks = SimpleNamespace(run=Mock(side_effect=hook_results))
    stop_hooks = Mock(side_effect=[(blocked, "correct it"), (False, "")])

    if interactive:
        state = InteractiveServices(adapter=adapter, clean=lambda *, text: text, dedupe=lambda *, calls: calls, collect_images=lambda **kwargs: [], partition_background=lambda **kwargs: ("", []), stop_hooks=stop_hooks, refresh_status=lambda **kwargs: None, execute_batch=execute, stop_hook_limit=3, hooks=hooks, background=background)
    else:
        state = HeadlessTurnState(context=context, model=adapter, conversation=conversation, execute_batch=execute, hooks=hooks, background=background)

    monkeypatch.setattr("necli.application.agent.headless_services._build_result_extras", lambda **kwargs: "")
    monkeypatch.setattr("necli.application.agent.interactive_services._build_result_extras", lambda **kwargs: "")

    outcome = asyncio.run(ModelToolLoop().run(profile=state.profile(), catalog=ToolCatalogView(get_schemas=lambda: [TOOL.descriptor]), budget=RunBudget(max_iterations=4)))
    assert outcome.stop_reason == "complete"
    expected = "Final answer"
    iterations = 3

    if chat:
        iterations = 1

    if blocked:
        expected = "Corrected answer"
        iterations += 1

        if chat:
            assert not requests[-1].tool_results
            assert requests[-1].messages[0].content
        else:
            assert requests[-1].tool_results
            assert requests[-1].extras
        assert state.stop_hook_count == 1

    assert outcome.iterations == iterations
    assert outcome.response.content == expected
    assert _pending_native_tool_calls(messages=conversation.session.messages) == []

    if chat:
        assert isinstance(conversation.session.messages[-1], AIMessage)
    else:
        assert "finish" in requests[2].messages[0].content
        assert isinstance(conversation.session.messages[-1], ToolMessage)

    if interactive:
        if chat:
            assert background.drain.call_count == iterations
        else:
            assert background.drain.call_count == 2
        assert state.final_text == expected
        assert context.waiting_for_background
        events = []

        for entry in context.event_handler.emit.call_args_list:
            if entry.args:
                events.append(entry.args[0])
            else:
                events.append(entry.kwargs["event"])

        if chat:
            assert not any(isinstance(event, StreamLifecycleEvent) for event in events)
        else:
            answer_index = next(index for index, event in enumerate(events) if isinstance(event, StreamLifecycleEvent) and event.kind == "finished" and event.text == expected)
            completion_index = next(index for index, event in enumerate(events) if isinstance(event, RoundProgressEvent) and event.kind == "waiting")
            assert answer_index < completion_index
    else:
        if chat:
            background.drain.assert_not_called()
        else:
            assert background.drain.call_count == 1

        assert state.finished == expected


@pytest.mark.parametrize("role, text", [("scout", "FINDINGS\nFound it\nIMPORTS\nNone"), ("implement", "IMPLEMENTATION\nDone\nCHANGED\nNone\nVERIFICATION\nChecked"), ("verify", "CHECKED\nRead\nGOAL\nNone\nOUTSTANDING\nNone"), ("merge", "Merged")])
@pytest.mark.parametrize("malformed", [False, True])
def test_subagent_requires_finish(monkeypatch, role, text, malformed):
    """Require explicit completion for every auxiliary role and retain native results"""
    runner = make_runner(index=0, prompt="task", provider_id="sample", model_id="sample", proof="", event_sink=RecordingSink(), run_id="run", control=control(), lease=None, role=role)
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    runner.catalog = RegistryToolCatalog(registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default))
    responses = [("plain answer", []), ("", [{"id": "end", "name": "finish", "args": {"text": text}}])]

    if malformed and role != "merge":
        responses.insert(1, ("", [{"id": "bad-end", "name": "finish", "args": {"text": "missing headings"}}]))

    async def request():
        """Return plain text followed by explicit completion"""
        return responses.pop(0)

    async def execute(*, calls):
        """Use the actual finish handler for auxiliary completion"""
        return [execute_finish(call=call) for call in calls]

    monkeypatch.setattr(runner, "_call_model_with_retry", request)
    monkeypatch.setattr(runner, "_execute_tool_calls", execute)
    assert any(schema["function"]["name"] == "finish" for schema in runner._tools_schema())
    iterations = len(responses)
    assert asyncio.run(runner._run_kernel()) == (text, iterations, None)
    assert any(isinstance(message, HumanMessage) and "finish" in message.content for message in runner.messages)
    assert any(isinstance(message, ToolMessage) and message.tool_call_id == "end" for message in runner.messages)
