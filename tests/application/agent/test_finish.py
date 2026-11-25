import asyncio
import json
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
from necli.application.agent.native_tool_stream import NativeToolStreamParser
from necli.application.agent.stream import LiveStream
from necli.application.agent.stream_execution import StreamExecutionState
from necli.application.history_mapper import _pending_native_tool_calls
from necli.core.models.agent_events import (
    NativeToolProgress,
    RoundProgressEvent,
    StreamChunkReceived,
    StreamLifecycleEvent,
)
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from necli.core.models.request import ModelRequest
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.providers._retry import stream_with_throttle_retry
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.finish import TOOL, execute_finish
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.stream_projection import StreamProjection
from tests.agent.explicit_services import MemoryCache, make_conversation
from tests.agent.subagents.helpers import control
from tests.agent.test_subagent_api import RecordingSink, make_runner


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("args", [{"text": []}, {"text": "ok", "extra": True}])
def test_finish_rejects_invalid_arguments(args):
    """Reject invalid completion arguments through the shared validator"""
    _, error = validate_and_normalize(tool_name="finish", args=args, descriptor=TOOL.descriptor)
    assert error is not None


@pytest.mark.parametrize("args, expected", [({}, ""), ({"text": None}, ""), ({"text": ""}, ""), ({"text": "Answer"}, "Answer")])
def test_finish_accepts_optional_text(args, expected):
    """Complete with an optional answer through the shared argument validator"""
    normalized, error = validate_and_normalize(tool_name="finish", args=args, descriptor=TOOL.descriptor)
    assert error is None
    result = execute_finish(call=ToolCall(tool_name="finish", command="finish", args=normalized))
    assert result.status == "ok"
    assert result.output == expected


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
    projection = CliAgentProjection()
    stream = StreamProjection(projection=projection)
    stream.emit(event=StreamLifecycleEvent(kind="started"))
    stream.emit(event=StreamLifecycleEvent(kind="finished", text="Hello"))
    assert len(output) == 1
    assert [item.kind for item in projection.render_store.items] == ["assistant"]
    assert projection.render_store.items[0].payload["text"] == "Hello"


def test_finish_stream_hides_native_tool_progress():
    """Keep completion arguments in the protocol without displaying partial tool UI"""
    events = []
    context = SimpleNamespace(tool_catalog=SimpleNamespace(get=lambda **kwargs: TOOL.descriptor), event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)), diagnostics=SimpleNamespace(record=Mock()))
    stream = LiveStream(model="sample", ctx=context)
    stream.on_native_tool_update(chunks=[{"index": 0, "id": "end", "name": "finish", "args": '{"text":"Hel'}])
    stream.on_native_tool_update(chunks=[{"index": 0, "args": 'lo"}'}])
    assert stream._native_parser.calls[0].parsed_args() == {"text": "Hello"}
    assert [event.text for event in events if isinstance(event, StreamChunkReceived)] == ["Hel", "Hello"]
    assert stream.buffer == ""
    assert not any(isinstance(event, NativeToolProgress) for event in events)
    assert not any(isinstance(event, RoundProgressEvent) and event.call for event in events)


@pytest.mark.parametrize("cancelled", [False, True])
def test_completion_preview_finalizes_without_duplicate(monkeypatch, cancelled):
    """Keep partial completion visible and store it once without a second answer"""
    output = []
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.print_block", lambda *, renderable: output.append(renderable))
    projection = CliAgentProjection()
    stream = StreamProjection(projection=projection)
    stream.emit(event=StreamLifecycleEvent(kind="started", index=4))
    stream.emit(event=StreamChunkReceived(kind="finish", text="Hel"))
    stream.emit(event=StreamChunkReceived(kind="finish", text="Hello"))
    stream.emit(event=StreamLifecycleEvent(kind="finished", text="", cancelled=cancelled))

    if not cancelled:
        stream.emit(event=StreamLifecycleEvent(kind="completed", text="Hello", index=4))

    assert len(output) == 1
    assert [item.payload["text"] for item in projection.render_store.items] == ["Hello"]
    assert projection.render_store.items[0].payload["message_num"] == 4
    assert stream.cancelled == cancelled


def test_completion_preview_updates_live_paragraph(monkeypatch):
    """Refresh the active paragraph even with ordinary live streaming disabled"""
    frames = []
    shell = SimpleNamespace(set_dynamic=lambda *, key, renderable: frames.append(renderable()), clear_dynamic=lambda **kwargs: None)
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.get_shell", lambda: shell)
    stream = StreamProjection(projection=CliAgentProjection())
    stream.emit(event=StreamLifecycleEvent(kind="started"))
    stream.emit(event=StreamChunkReceived(kind="finish", text="First"))
    stream.emit(event=StreamChunkReceived(kind="finish", text="First second"))
    assert len(frames) == 2
    stream.emit(event=StreamChunkReceived(kind="tool_prefix", text="Prefix"))
    assert stream.text == "First second"
    stream.block_streamer.reset()


def test_completion_without_preview_and_corrected_completion(monkeypatch):
    """Render nonstreamed answers and distinct corrected completions normally"""
    output = []
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.print_block", lambda *, renderable: output.append(renderable))
    projection = CliAgentProjection()
    stream = StreamProjection(projection=projection)
    stream.emit(event=StreamLifecycleEvent(kind="completed", text="First", index=2))
    stream.emit(event=StreamLifecycleEvent(kind="started", index=3))
    stream.emit(event=StreamChunkReceived(kind="finish", text="Draft"))
    stream.emit(event=StreamLifecycleEvent(kind="finished"))
    stream.emit(event=StreamLifecycleEvent(kind="completed", text="Corrected", index=3))
    assert len(output) == 3
    assert [item.payload["text"] for item in projection.render_store.items] == ["First", "Draft", "Corrected"]


@pytest.mark.parametrize("cumulative", [False, True])
@pytest.mark.parametrize("text", ['Hello\n"quoted"\\tab\tПривет', "Unicode \U0001f680 end", ""])
def test_completion_preview_decodes_every_fragment_boundary(text, cumulative):
    """Decode partial strings and escape sequences without exposing JSON syntax"""
    parser = NativeToolStreamParser()
    arguments = json.dumps(obj={"text": text}, ensure_ascii=True)
    preview = ""

    for position in range(len(arguments)):
        if cumulative:
            piece = arguments[:position + 1]
        else:
            piece = arguments[position]

        parser.feed(chunks=[{"index": 0, "name": "finish", "args": piece}])
        updated = parser.calls[0].preview_text()
        assert updated.startswith(preview)
        assert text.startswith(updated)
        preview = updated

    assert preview == text
    assert parser.calls[0].parsed_args() == {"text": text}


@pytest.mark.parametrize("arguments, expected", [('{"text":null}', ""), ('{"text":42}', ""), ('{"other":"value"}', ""), ('{"text":"safe\\qbad', "safe"), ('{"text":"safe\\uZZZZ', "safe")])
def test_completion_preview_nonstring_and_invalid_escape(arguments, expected):
    """Keep invalid values and unfinished escapes out of visible text"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[{"index": 0, "name": "finish", "args": arguments}])
    assert parser.calls[0].preview_text() == expected


def test_completion_preview_arrives_before_json_closes():
    """Expose text before its enclosing string or object is complete"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[{"index": 0, "name": "finish", "args": '  { "text" : "First'}])
    assert parser.calls[0].preview_text() == "First"
    assert parser.calls[0].parsed_args() is None
    parser.feed(chunks=[{"index": 0, "args": ' second"}'}])
    assert parser.calls[0].preview_text() == "First second"


def test_completion_preview_resets_abandoned_attempt():
    """Replace failed provider arguments rather than concatenate separate attempts"""
    events = []
    context = SimpleNamespace(tool_catalog=SimpleNamespace(get=lambda **kwargs: TOOL.descriptor), event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)), diagnostics=SimpleNamespace(record=Mock()))
    stream = LiveStream(model="sample", ctx=context)
    stream.on_native_tool_update(chunks=[{"index": 0, "name": "finish", "args": '{"text":"Abandoned', "reset": True}])
    stream.on_native_tool_update(chunks=[{"index": 0, "name": "finish", "args": '{"text":"Recovered"}', "reset": True}])
    assert stream._native_parser.calls[0].parsed_args() == {"text": "Recovered"}
    assert [event.text for event in events if isinstance(event, StreamChunkReceived)] == ["Abandoned", "Recovered"]
    assert len([event for event in events if isinstance(event, StreamLifecycleEvent) and event.kind == "preview_reset"]) == 2


def test_retry_publishes_completion_preview_before_accepting_attempt(monkeypatch):
    """Stream only completion previews and reset them when a provider attempt fails"""
    monkeypatch.setattr("necli.infrastructure.providers._retry._backoff_delay", lambda *args: 0)
    published = []
    attempts = []

    def factory():
        """Create a failed preview followed by a confirmed completion"""
        attempts.append(len(attempts))
        attempt = attempts[-1]

        async def chunks():
            """Assert preview delivery before yielding the terminal metadata"""
            yield AIMessageChunk(content="", tool_call_chunks=[{"index": 0, "id": "end", "name": "finish", "args": '{"text":"Preview'}])
            assert published[-1][0]["args"] == '{"text":"Preview'
            assert published[-1][0]["reset"]

            if attempt == 0:
                raise RuntimeError("transient preview error")

            yield AIMessageChunk(content="", tool_call_chunks=[{"index": 0, "args": '"}'}], response_metadata={"finish_reason": "tool_calls"})

        return chunks()

    result = asyncio.run(stream_with_throttle_retry(astream_factory=factory, on_chunk=lambda _: None, on_tool_chunk=published.append))
    assert len(attempts) == 2
    assert result.tool_calls[0]["args"] == {"text": "Preview"}
    assert len([chunk for batch in published for chunk in batch if chunk.get("reset")]) == 2


def test_failed_finish_does_not_complete():
    """Ignore unsuccessful completion results"""
    assert finish_text(results=[ToolResult(name="finish", status="error", output="invalid")]) is None
    assert finish_text(results=[ToolResult(name="finish", status="ok", output="")]) == ""


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("without_text", [False, True])
def test_turn_requires_finish_and_keeps_background_notifications(interactive, blocked, chat, without_text, monkeypatch):
    """Run text correction and explicit completion through the actual shared loop"""
    chat = chat and interactive
    completion_args = {"text": "Final answer"}

    if without_text:
        completion_args = {}

    responses = [AIMessage(content="Final answer"), AIMessage(content="", tool_calls=[{"id": "end", "name": "finish", "args": completion_args}])]

    if chat:
        responses = [AIMessage(content="Final answer")]
    else:
        responses.insert(0, AIMessage(content="", tool_calls=[{"id": "invalid-end", "name": "finish", "args": {"text": []}}]))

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
            args, error = validate_and_normalize(tool_name=call.tool_name, args=call.args, descriptor=TOOL.descriptor)

            if error is not None:
                results.append(ToolResult(name="finish", status="error", output=error, source_call_id=call.id))
            else:
                results.append(execute_finish(call=ToolCall(tool_name=call.tool_name, command=call.command, args=args, id=call.id)))

        return results

    session = SimpleNamespace(add_assistant_message=Mock(), add_system_message=Mock(), add_tool_call_message=Mock(), add_tool_result=Mock())
    adapter = SimpleNamespace(canonical_request=ModelRequest(messages=(), system_prompt=""), request=request, conversation=conversation, ctx=None, model="sample", session=session, execution_state=StreamExecutionState())
    context = SimpleNamespace(working_dir=".", step_tracker=SimpleNamespace(reset=Mock()), event_handler=Mock(), conversation=conversation, background_manager=SimpleNamespace(running=lambda: True), waiting_for_background=False, interrupted=False, api_session=None, tool_catalog=SimpleNamespace(get=lambda **kwargs: TOOL.descriptor), result_cache=MemoryCache())
    context.has_running_subagents = lambda: False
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
        assert requests[2].messages[0].content == "Continue executing the task or end the turn by calling finish. If you already gave the answer in your previous response, call finish with no arguments ({}) and do not repeat the answer"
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

        if without_text and not chat:
            assert stop_hooks.call_args_list[0].kwargs["final_text"] == "Final answer"
            saved_answers = [entry.kwargs["content"] for entry in session.add_assistant_message.call_args_list]
            assert saved_answers.count("Final answer") == 1

        if chat or (without_text and not blocked):
            assert not any(isinstance(event, StreamLifecycleEvent) for event in events)
        else:
            answer_index = next(index for index, event in enumerate(events) if isinstance(event, StreamLifecycleEvent) and event.kind == "completed" and event.text == expected)
            completion_index = next(index for index, event in enumerate(events) if isinstance(event, RoundProgressEvent) and event.kind == "waiting")
            assert answer_index < completion_index
    else:
        if chat:
            background.drain.assert_not_called()
        else:
            assert background.drain.call_count == 1

        assert hooks.run.call_args_list[0].kwargs["payload"]["final_response"] == "Final answer"
        assert state.finished == expected


@pytest.mark.parametrize("role, text", [("scout", "FINDINGS\nFound it\nCODE\nIMPORTS\nNone"), ("implement", "IMPLEMENTATION\nDone\nCHANGED\nNone\nVERIFICATION\nChecked"), ("verify", "CHECKED\nRead\nGOAL\nNone\nOUTSTANDING\nNone"), ("merge", "Merged")])
@pytest.mark.parametrize("malformed", [False, True])
def test_subagent_completes_with_text(monkeypatch, role, text, malformed):
    """Complete auxiliary roles with ordinary text and bounded format correction"""
    runner = make_runner(index=0, prompt="task", provider_id="sample", model_id="sample", proof="", event_sink=RecordingSink(), run_id="run", control=control(), lease=None, role=role)
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    runner.catalog = RegistryToolCatalog(registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default))
    responses = [(text, [])]

    if malformed and role != "merge":
        responses.insert(0, ("missing headings", []))

    async def request():
        """Return scripted ordinary answers"""
        return responses.pop(0)

    monkeypatch.setattr(runner, "_call_model_with_correction", request)
    assert not any(schema["function"]["name"] == "finish" for schema in runner._tools_schema())
    rejected = asyncio.run(runner._execute_tool_calls(calls=[ToolCall(tool_name="finish", command="finish", args={"text": text})]))
    assert rejected[0].status == "error"
    iterations = len(responses)
    assert asyncio.run(runner._run_kernel()) == (text, iterations, None)
    assert not any(isinstance(message, HumanMessage) and "finish" in message.content for message in runner.messages)
    assert not any(isinstance(message, ToolMessage) for message in runner.messages)
