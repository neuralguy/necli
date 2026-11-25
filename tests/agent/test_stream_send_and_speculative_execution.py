from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.stream import LiveStream
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.agent.streaming import StreamingToolPipeline
from necli.application.agent.telemetry import NullTelemetrySink, RunTelemetry
from necli.application.model_invocation import ModelInvocationService
from necli.application.tools import model_schemas as tool_schemas
from necli.core.models.agent_events import (
    ModelResponseReceived,
    RoundProgressEvent,
    StreamChunkReceived,
    StreamLifecycleEvent,
)
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.tools import ToolResult
from necli.infrastructure.configuration import paths as config_paths
from necli.infrastructure.persistence import settings_store as config_settings
from tests.agent.explicit_services import TestCatalog, make_conversation, make_run

FAKE_SCHEMA = [{"type": "function", "function": {"name": "shell", "parameters": {}}}]


class RecordingSink:
    """Collect application streaming events without presentation dependencies"""

    def __init__(self) -> None:
        """Initialize captured application events"""
        self.events = []

    def emit(self, *, event) -> None:
        """Record an application event"""
        self.events.append(event)


class FakeApi:
    """Record application invocation calls and replay scripted responses"""

    def __init__(self, responses: list[dict]) -> None:
        """Store the scripted response sequence"""
        self.responses = responses
        self.calls: list[dict] = []

    async def __call__(self, text, **kwargs) -> dict:
        """Replay one scripted response and drive its stream callbacks"""
        self.calls.append({"text": text, **kwargs})
        response = self.responses[len(self.calls) - 1]
        on_text = kwargs.get("on_chunk")
        on_reasoning = kwargs.get("on_reasoning_chunk")

        if on_text is not None and response.get("text"):
            await on_text(response["text"])

        if on_reasoning is not None and response.get("reasoning_content"):
            on_reasoning(response["reasoning_content"])

        return {
            "text": response.get("text", ""),
            "tool_calls": response.get("tool_calls", []),
            "reasoning_content": response.get("reasoning_content", ""),
            "usage": response.get("usage", {}),
            "finish_reason": response.get("finish_reason"),
            "stream_incomplete": response.get("stream_incomplete", False),
            "autoprune": {},
        }


@pytest.fixture
def isolated_config(isolated_necli_home, isolated_log_dir, monkeypatch):
    """Bind hook and config files into one isolated NECLI_HOME"""
    monkeypatch.setenv("NECLI_HOME", str(isolated_necli_home))
    monkeypatch.setenv("NECLI_LOG_DIR", str(isolated_log_dir))
    monkeypatch.setattr(config_paths, "CONFIG_FILE", isolated_necli_home / "config.json")
    monkeypatch.setattr(config_settings, "CONFIG_FILE", isolated_necli_home / "config.json")
    monkeypatch.setattr(config_settings, "_config_cache", None)
    yield isolated_necli_home
    monkeypatch.setattr(config_settings, "_config_cache", None)


@pytest.fixture
def stream_context(tmp_path: Path, isolated_config):
    """Yield an isolated AgentContext wired for streaming assertions"""
    workdir = tmp_path / "work"
    workdir.mkdir()
    context = AgentContext(working_dir=str(workdir), mode="agent", silent_console=True)
    context.event_handler = RecordingSink()
    context.conversation = make_conversation(model_id="stub-model")

    def model_tools(*, mode):
        """Project the mocked transport schemas into canonical tool descriptors"""
        return tuple(
            replace(
                TestCatalog().get(name=schema["function"]["name"]),
                description=schema["function"].get("description", ""),
                input_schema=schema["function"]["parameters"],
            )
            for schema in tool_schemas.get_tool_schemas(mode=mode)
        )

    context.tool_catalog = SimpleNamespace(descriptors=model_tools, get=TestCatalog().get)
    make_run(context=context, conversation=context.conversation)
    context.run_telemetry = RunTelemetry(sink=NullTelemetrySink())
    context._turn_stats = context.run_telemetry.start_turn(session_id=context.session_id)
    yield context


@pytest.mark.parametrize(
    "response_text",
    ["streamed answer", "<think>reasoning</think>\nanswer", "<think>unfinished reasoning"],
)
def test_stream_send_returns_response_tuple(stream_context, monkeypatch, response_text):
    """Assert the streaming send returns its full response tuple"""
    fake = FakeApi(
        responses=[{"text": response_text, "usage": {"input_tokens": 3, "output_tokens": 5}}]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    result = asyncio.run(
        StreamRequestAdapter(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="hello"),), system_prompt=""
            ),
            conversation=stream_context.conversation,
            model="stub-model",
            ctx=stream_context,
        ).send()
    )

    response, inline_results, inline_keys, usage, native_calls, reasoning, finish, incomplete = (
        result
    )
    assert response == response_text
    assert [
        event.text
        for event in stream_context.event_handler.events
        if isinstance(event, ModelResponseReceived)
    ] == [response_text]
    assert inline_results == []
    assert inline_keys == []
    assert usage == {"input_tokens": 3, "output_tokens": 5, "cache_read_tokens": 0}
    assert native_calls == []
    assert reasoning == ""
    assert finish == ""
    assert incomplete is False


@pytest.mark.parametrize(
    "response_text", ["<think>reasoning</think>\nanswer", "<think>unfinished reasoning"]
)
def test_cancelled_stream_preserves_inline_think_blocks(
    stream_context, monkeypatch, response_text
):
    """Preserve inline reasoning in interrupted response events and session writes"""
    saved = []

    def save_message(**kwargs):
        """Record the interrupted assistant message sent to persistence"""
        saved.append(kwargs)

    async def send(self, *, text, **kwargs):
        """Stream response text before cancellation interrupts the request"""
        await kwargs["on_chunk"](response_text)
        raise asyncio.CancelledError

    monkeypatch.setattr(target=ModelInvocationService, name="send", value=send)
    monkeypatch.setattr(
        target=tool_schemas, name="get_tool_schemas", value=lambda mode: FAKE_SCHEMA
    )
    adapter = StreamRequestAdapter(
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="hello"),), system_prompt=""
        ),
        conversation=stream_context.conversation,
        model="stub-model",
        ctx=stream_context,
        session=SimpleNamespace(add_assistant_message=save_message, add_runtime_event=lambda **kwargs: saved.append({"runtime_event": kwargs["content"]})),
    )

    with pytest.raises(expected_exception=asyncio.CancelledError):
        asyncio.run(main=adapter.send())

    responses = [
        event
        for event in stream_context.event_handler.events
        if isinstance(event, ModelResponseReceived)
    ]
    assert [event.text for event in responses] == [response_text]
    assert responses[0].cancelled is True
    from necli.application.prompts.runtime_events import format_runtime_event
    assert saved == [
        {
            "content": response_text,
            "model": "stub-model",
            "usage": None,
        },
        {"runtime_event": format_runtime_event("response_interrupted", "Interrupted by user")},
    ]


def test_text_and_reasoning_updates_reach_event_handler(stream_context, monkeypatch):
    """Assert streamed text and reasoning chunks reach the event handler"""
    fake = FakeApi(
        responses=[
            {
                "text": "visible answer",
                "reasoning_content": "thinking hard",
            }
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    asyncio.run(
        StreamRequestAdapter(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="q"),), system_prompt=""
            ),
            conversation=stream_context.conversation,
            model="stub-model",
            ctx=stream_context,
        ).send()
    )

    kinds = [
        (event.kind, event.text)
        for event in stream_context.event_handler.events
        if isinstance(event, StreamChunkReceived)
    ]
    assert ("reasoning", "thinking hard") in kinds
    assert ("text", "visible answer") in kinds


def test_stream_lifecycle_emits_reasoning_and_final_text(stream_context, monkeypatch):
    """Assert lifecycle facts carry reasoning and the completed response"""
    fake = FakeApi(responses=[{"text": "answer", "reasoning_content": "deep thought"}])
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    asyncio.run(
        StreamRequestAdapter(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="q"),), system_prompt=""
            ),
            conversation=stream_context.conversation,
            model="stub-model",
            ctx=stream_context,
        ).send()
    )

    lifecycle = [
        event
        for event in stream_context.event_handler.events
        if isinstance(event, StreamLifecycleEvent)
    ]
    assert [event.kind for event in lifecycle] == ["started", "finished"]
    assert lifecycle[-1].reasoning == "deep thought"
    assert lifecycle[-1].text == "answer"


def test_on_text_complete_reconciles_final_text(stream_context, monkeypatch):
    """Assert the final provider text reconciles the streamed buffer"""
    fake = FakeApi(responses=[{"text": "complete final text"}])

    async def send(self, *, text, **kwargs):
        """Replay one response with streamed text shorter than the final text"""
        result = await fake(text, **kwargs)
        on_text = kwargs.get("on_chunk")

        if on_text is not None:
            await on_text("complete final")

        return result

    monkeypatch.setattr(ModelInvocationService, "send", send)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    result = asyncio.run(
        StreamRequestAdapter(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="q"),), system_prompt=""
            ),
            conversation=stream_context.conversation,
            model="stub-model",
            ctx=stream_context,
        ).send()
    )

    assert result[0] == "complete final text"


def test_stream_send_records_usage_once(stream_context, monkeypatch):
    """Assert provider usage is accounted once per model response"""
    fake = FakeApi(
        responses=[{"text": "usage answer", "usage": {"input_tokens": 7, "output_tokens": 11}}]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    asyncio.run(
        StreamRequestAdapter(
            canonical_request=ModelRequest(
                messages=(ModelMessage(role="user", content="q"),), system_prompt=""
            ),
            conversation=stream_context.conversation,
            model="stub-model",
            ctx=stream_context,
        ).send()
    )

    usage_events = [
        event
        for event in stream_context.event_handler.events
        if isinstance(event, RoundProgressEvent) and event.kind == "usage"
    ]
    assert len(usage_events) == 1
    assert usage_events[0].usage == {"input_tokens": 7, "output_tokens": 11, "cache_read_tokens": 0}
    assert stream_context._turn_stats.output_tokens == 11
    assert stream_context._turn_stats.input_tokens == 7


def test_repeated_native_tool_updates_execute_each_sealed_call_once(stream_context, monkeypatch):
    """Assert native tool updates run each sealed call once through drain"""
    executed: list[str] = []

    async def execute(*, calls, event_handler, context):
        """Record native executions and return matching results"""
        assert context is stream_context
        executed.extend(call.tool_name for call in calls)
        return [ToolResult(name=call.tool_name, status="ok", output="done") for call in calls]

    monkeypatch.setattr("necli.application.agent.stream.execute_and_show_async", execute)
    stream = LiveStream(model="stub-model", ctx=stream_context)
    chunks = [
        {
            "index": 0,
            "name": "shell",
            "args": '{"command":"echo one"}',
            "id": "one",
            "confirmed": True,
        },
        {
            "index": 1,
            "name": "shell",
            "args": '{"command":"echo two"}',
            "id": "two",
            "confirmed": True,
        },
    ]

    async def scenario():
        """Feed split tool updates and drain pending executions"""
        stream.on_native_tool_update(chunks=chunks)
        stream.on_native_tool_update(chunks=chunks)
        await stream.drain_pending_executions()

    asyncio.run(scenario())

    assert executed == ["shell", "shell"]
    assert [result.name for result in stream.inline_results] == ["shell", "shell"]
    assert stream.inline_call_keys == [
        ("shell", '{"command": "echo one"}'),
        ("shell", '{"command": "echo two"}'),
    ]
    stream_progress = [
        event
        for event in stream_context.event_handler.events
        if isinstance(event, RoundProgressEvent)
        and event.kind == "stream"
        and event.call == "shell"
    ]
    assert len(stream_progress) == 4


def test_pipeline_schedule_starts_task_and_records_index():
    """Assert a speculative task starts and its index is recorded"""

    async def scenario() -> None:
        """Schedule and await one speculative task"""
        pipeline = StreamingToolPipeline()

        async def result() -> str:
            """Return the scheduled result"""
            return "done"

        task = pipeline.schedule(coroutine=result(), index=0, name="shell")

        assert task is not None
        assert pipeline.scheduled_indexes == {0}
        assert await task == "done"
        assert pipeline.pending_tasks == [task]

    asyncio.run(scenario())


def test_pipeline_schedule_rejects_duplicate_index_and_closes_coroutine():
    """Assert duplicate indexes close the extra coroutine"""

    async def scenario() -> None:
        """Schedule the same index twice"""
        pipeline = StreamingToolPipeline()

        async def result() -> str:
            """Return one scheduled result"""
            return "done"

        async def unused() -> str:
            """Return a result that must not be scheduled"""
            return "unused"

        first = pipeline.schedule(coroutine=result(), index=3, name="shell")
        duplicate = pipeline.schedule(coroutine=unused(), index=3, name="shell")

        assert first is not None
        assert duplicate is None
        assert pipeline.scheduled_indexes == {3}
        assert await first == "done"

    asyncio.run(scenario())


def test_pipeline_cancel_cancels_and_clears_pending_tasks():
    """Assert cancellation cancels pending tasks and empties the pipeline"""

    async def scenario() -> None:
        """Cancel one running speculative task"""
        pipeline = StreamingToolPipeline()
        started = asyncio.Event()

        async def waiting() -> None:
            """Wait for cancellation after signaling task start"""
            started.set()
            await asyncio.Event().wait()

        task = pipeline.schedule(coroutine=waiting(), index=1, name="shell")
        assert task is not None
        await started.wait()
        pipeline.cancel()
        await asyncio.gather(task, return_exceptions=True)

        assert pipeline.pending_tasks == []
        assert task.cancelled()

    asyncio.run(scenario())
