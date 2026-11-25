from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from necli.application import model_invocation
from necli.application.agent.context import AgentContext, get_current_context, use_agent_context
from necli.application.agent.stream import LiveStream, StreamEarlyAbort
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.diagnostics import NullDiagnosticSink
from necli.bootstrap.model_invocation import build_api_session
from necli.core.models.messages import ModelMessage
from necli.core.models.provider_messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from necli.core.models.request import GenerationParameters, ModelRequest
from necli.core.models.streaming import (
    Completed,
    ModelRetryAttempted,
    ModelRetryScheduled,
    ReasoningDelta,
    TextDelta,
)
from necli.infrastructure.providers._retry import with_throttle_retry


def _test_session():
    """Provide the required explicit transport dependency without network I/O."""
    return build_api_session(provider_id="sample", model_id="model", gateway=Mock())


def _test_conversation(*, session=None):
    """Exercise the canonical model gateway with an owned invocation service."""
    session = session or _test_session()
    invoker = model_invocation.ModelInvocationService(
        session=session,
        diagnostics=NullDiagnosticSink(),
        cache=Mock(),
        read_images=lambda **kwargs: [],
        sanitize=lambda *, text: text,
        prune_options=lambda **kwargs: {},
    )
    return model_invocation.ApplicationModelConversation(
        session=session,
        invoker=invoker,
        schema_provider=lambda **kwargs: [],
    )


def test_legacy_gateway_events_use_native_transport(monkeypatch):
    """Assert normalized events derive from the real legacy API call"""
    session = _test_session()
    gateway_conversation = _test_conversation(session=session)
    calls = []

    async def send(self, *, text, **kwargs):
        """Produce one response through the patched native transport boundary"""
        calls.append((text, kwargs))
        await kwargs["on_chunk"]("answer")
        kwargs["on_reasoning_chunk"]("reason")
        return {
            "text": "answer",
            "usage": {"input_tokens": 3, "output_tokens": 2},
            "tool_calls": [],
            "finish_reason": "stop",
        }

    monkeypatch.setattr(model_invocation.ModelInvocationService, "send", send)
    request = ModelRequest(messages=(), system_prompt="system")
    events = asyncio.run(_collect_events(conversation=gateway_conversation, request=request))

    assert calls[0][0] == ""
    assert calls[0][1]["system_prompt"] == "system"
    assert isinstance(events[0], TextDelta)
    assert isinstance(events[1], ReasoningDelta)
    assert isinstance(events[-1], Completed)


def test_gateway_preserves_metadata_and_cancels_producer(monkeypatch):
    """Preserve terminal billing metadata and close an aborted live producer"""
    stopped = []
    result = {
        "text": "answer",
        "usage": {"input": 9, "output": 4, "cache_read": 3, "cache_read_factor": 0.1},
        "tool_calls": [{"id": "native-id", "name": "shell", "args": {"command": "pwd"}}],
        "reasoning_content": "reason",
        "finish_reason": "length",
        "stream_incomplete": True,
        "autoprune": {"enabled": True},
    }

    async def send(self, *, text, **kwargs):
        """Publish cumulative live updates with observable producer cleanup"""
        try:
            await kwargs["on_chunk"]("a")
            await kwargs["on_chunk"]("answer")
            return result
        finally:
            stopped.append(True)

    monkeypatch.setattr(model_invocation.ModelInvocationService, "send", send)
    conversation = _test_conversation()
    request = ModelRequest(
        messages=(ModelMessage(role="user", content="hello"),), system_prompt="system"
    )
    events = asyncio.run(_collect_events(conversation=conversation, request=request))
    completed = events[-1]
    assert completed.metadata == result
    assert completed.usage.input_tokens == 9
    assert completed.usage.cache_read_tokens == 3
    assert completed.message.tool_calls[0].id == "native-id"
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["a", "answer"]

    async def abort():
        """Close the event iterator while its producer awaits consumption"""
        stream = conversation.events(request=request)
        await anext(stream)
        await stream.aclose()

    asyncio.run(abort())
    assert stopped == [True, True]


def test_gateway_preserves_request_context_and_parameters(monkeypatch):
    """Forward message roles and generation controls with the active permission context"""
    seen = []
    retries = []
    monkeypatch.setattr(
        "necli.infrastructure.providers._retry._backoff_delay", lambda attempt, exc: 0
    )
    context = AgentContext(
        event_handler=SimpleNamespace(emit=lambda *, event: retries.append(event))
    )
    session = _test_session()
    conversation = _test_conversation(session=session)
    attempts = []

    async def operation():
        """Fail once before succeeding through the bound retry sink"""
        attempts.append(True)

        if len(attempts) == 1:
            raise RuntimeError("transient")

        return {"text": "ok", "tool_calls": [], "usage": {}}

    async def send(self, *, text, **kwargs):
        """Observe the producer context and overridden generation parameters"""
        assert get_current_context() is context
        assert text == "last"
        seen.append(kwargs["generation_options"])
        assert [type(message) for message in session.messages] == [
            SystemMessage,
            HumanMessage,
            AIMessage,
            ToolMessage,
        ]
        assert session.messages[-1].tool_call_id == "source-id"
        return await with_throttle_retry(coro_factory=operation, event_sink=kwargs["event_sink"])

    monkeypatch.setattr(model_invocation.ModelInvocationService, "send", send)
    request = ModelRequest(
        messages=(
            ModelMessage(role="system", content="rule"),
            ModelMessage(role="user", content="first"),
            ModelMessage(role="assistant", content="answer"),
            ModelMessage(role="tool", content="output", tool_call_id="source-id", name="shell"),
            ModelMessage(role="user", content="last"),
        ),
        system_prompt="",
        parameters=GenerationParameters(temperature=0.2, max_tokens=17, top_p=0.8),
        event_sink=context.event_handler,
    )

    with use_agent_context(context=context):
        events = asyncio.run(_collect_events(conversation=conversation, request=request))

    assert isinstance(events[-1], Completed)
    assert seen[0]["temperature"] == 0.2
    assert seen[0]["max_tokens"] == 17
    assert seen[0]["top_p"] == 0.8
    assert not hasattr(session, "_llm")
    assert [type(event) for event in retries] == [ModelRetryScheduled, ModelRetryAttempted]


def test_gateway_cancellation_closes_live_transport(monkeypatch):
    """Cancel an active transport and await its cleanup without swallowing cancellation"""
    stopped = []

    async def scenario():
        """Cancel the event consumer while the native producer is active"""
        started = asyncio.Event()

        async def send(self, *, text, **kwargs):
            """Remain active until cancellation reaches the native transport"""
            try:
                started.set()
                await asyncio.Future()
            finally:
                stopped.append(True)

        monkeypatch.setattr(model_invocation.ModelInvocationService, "send", send)
        conversation = _test_conversation()
        task = asyncio.create_task(
            coro=_collect_events(
                conversation=conversation, request=ModelRequest(messages=(), system_prompt="")
            )
        )
        await started.wait()
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            return

        raise AssertionError("Cancellation was swallowed")

    asyncio.run(scenario())
    assert stopped == [True]


def test_consumer_early_abort_closes_queue_producer(monkeypatch, tmp_path):
    """Close the actual legacy producer when the streaming consumer rejects text"""
    stopped = []
    seen = []
    context = AgentContext(
        working_dir=str(tmp_path),
        silent_console=True,
        event_handler=SimpleNamespace(emit=lambda *, event: None),
    )
    context.conversation = _test_conversation()
    context.tool_catalog = SimpleNamespace(descriptors=lambda *, mode: ())
    context.diagnostics = NullDiagnosticSink()

    async def send(self, *, text, **kwargs):
        """Wait for callback consumption and record transport cleanup"""
        try:
            assert get_current_context() is context
            await kwargs["on_chunk"]("partial")
            raise AssertionError("Transport continued after consumer abort")
        finally:
            stopped.append(True)

    async def reject(self, text):
        """Reject the chunk in the actual streaming consumer"""
        seen.append(get_current_context())
        self.buffer = text
        raise StreamEarlyAbort()

    monkeypatch.setattr(model_invocation.ModelInvocationService, "send", send)
    monkeypatch.setattr(LiveStream, "on_text_update", reject)

    async def scenario():
        """Run the streaming send with the shared permission context"""
        with use_agent_context(context=context):
            adapter = StreamRequestAdapter(
                canonical_request=ModelRequest(
                    messages=(ModelMessage(role="user", content="hello"),), system_prompt=""
                ),
                conversation=context.conversation,
                model="model",
                ctx=context,
            )
            return await adapter.send()

    result = asyncio.run(scenario())
    assert result[0] == "partial"
    assert stopped == [True]
    assert seen == [context]


async def _collect_events(*, conversation, request):
    """Collect all events from one model conversation request"""
    return [event async for event in conversation.events(request=request)]
