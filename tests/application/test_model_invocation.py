from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_access import ApplicationModelAccess
from necli.application.model_invocation import ApplicationModelConversation, ModelInvocationService
from necli.application.history_mapper import restore_api_session_history
from necli.bootstrap.session import create_session_service
from necli.core.models.agent import ModelSelection
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.provider_messages import AIMessage, SystemMessage
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, ReasoningDelta, TextDelta
from necli.infrastructure.tools.runtime.result_cache import ResultCache


class FakeConversation:
    """Yield deterministic model response events"""

    capabilities = None

    async def events(self, *, request):
        """Yield text and a terminal response for a normalized request"""
        self.request = request
        yield TextDelta(text="answer")
        yield Completed(
            message=None, metadata={"text": "answer", "raw_text": "answer", "usage": {"input": 2}}
        )

    def activate(self):
        """Provide the model conversation activation context"""
        return self

    def reset(self):
        """Reset fake transport state"""

    def close_pending_calls(self, reason):
        """Close no pending fake calls"""
        return 0

    async def close(self):
        """Close the fake transport"""


class FakeGateway:
    """Record model selections and return a fake conversation"""

    def __init__(self):
        """Initialize request observations"""
        self.conversation = FakeConversation()

    def open(self, *, selection):
        """Return one fake conversation"""
        return self.conversation

    async def close(self):
        """Close the fake gateway"""


def test_invocation_streams_text_persists_messages_and_bills_usage():
    """Assert service callbacks and app session persistence"""
    gateway = FakeGateway()
    session = ApiSession(provider_id="sample", model_id="model", gateway=gateway)
    received = []
    result = asyncio.run(
        ModelInvocationService(
            session=session,
            diagnostics=NullDiagnosticSink(),
            cache=ResultCache(),
            read_images=lambda **kwargs: [],
            sanitize=lambda **kwargs: kwargs["text"],
            prune_options=lambda **kwargs: {},
        ).send(text="question", on_chunk=received.append)
    )

    assert received == ["answer"]
    assert result["raw_text"] == "answer"
    assert session.messages[0].content == "question"
    assert session.messages[1].content == "answer"
    assert gateway.conversation.request.bill_usage is True


def test_loaded_session_keeps_current_system_prompt_and_historical_notices(tmp_path):
    """Exercise disk persistence, history restoration and the next outgoing request"""
    storage = create_session_service(
        root=tmp_path / "sessions",
        pricing=ModelPricingCatalog(),
        token_counter=LocalTokenCounter(),
    )
    persisted = storage.create(working_dir=str(object=tmp_path))
    persisted.add_system_message(content="historical leading notice")
    persisted.add_user_message(content="original question")
    persisted.add_system_message(content="background findings before tool")
    persisted.add_tool_call_message(
        tool_calls=[{"id": "call-1", "name": "read", "args": {"path": "file"}}]
    )
    persisted.add_system_message(content="background findings before result")
    persisted.add_tool_result(content="$ read\nfile contents")
    storage.save(session=persisted)
    loaded = storage.load(session_id=persisted.id)
    assert loaded is not None
    gateway = FakeGateway()
    active = ApiSession(provider_id="sample", model_id="model", gateway=gateway)
    restore_api_session_history(session=loaded, api_session=active)
    invoker = ModelInvocationService(
        session=active,
        diagnostics=NullDiagnosticSink(),
        cache=ResultCache(),
        read_images=lambda **kwargs: [],
        sanitize=lambda **kwargs: kwargs["text"],
        prune_options=lambda **kwargs: {},
    )
    asyncio.run(invoker.send(text="next question", system_prompt="current project and role instructions"))
    messages = gateway.conversation.request.native_messages
    assert isinstance(messages[0], SystemMessage)
    assert messages[0].content == "current project and role instructions"
    assert messages[1].content == "historical leading notice"
    assert messages[2].content == (
        "original question\n\nbackground findings before tool\n\nbackground findings before result"
    )
    assert messages[3].tool_calls[0]["id"] == "call-1"
    assert messages[4].tool_call_id == "call-1"
    assert messages[4].content == "$ read\nfile contents"
    assert messages[5].content == "next question"
    assert not any(message.content == messages[0].content for message in active.messages)


def test_auxiliary_model_access_disables_billing():
    """Assert auxiliary request returns an AI message without billing"""
    gateway = FakeGateway()
    access = ApplicationModelAccess(schema_provider=lambda **kwargs: [], gateway=gateway)
    response = asyncio.run(
        access.request(
            selection=ModelSelection(provider_id="sample", model_id="model"),
            messages=[AIMessage(content="prompt")],
            tools=[],
        )
    )

    assert response.content == "answer"
    assert gateway.conversation.request.bill_usage is False


def test_conversation_uses_injected_invoker_and_schema_projection():
    """Exercise canonical conversation requests through injected preparation collaborators"""
    gateway = FakeGateway()
    session = ApiSession(provider_id="sample", model_id="model", gateway=gateway)
    invoker = ModelInvocationService(
        session=session,
        diagnostics=NullDiagnosticSink(),
        cache=ResultCache(),
        read_images=lambda **kwargs: [],
        sanitize=lambda **kwargs: kwargs["text"],
        prune_options=lambda **kwargs: {},
    )
    projections = []

    def schema_provider(*, descriptors):
        """Record the exact requested catalog and return provider schemas"""
        projections.append(descriptors)
        return [{"type": "function"}]

    conversation = ApplicationModelConversation(
        session=session, invoker=invoker, schema_provider=schema_provider
    )
    result = asyncio.run(
        conversation.invoke(
            request=ModelRequest(messages=(), system_prompt="instructions", stream=True)
        )
    )
    assert isinstance(result, Completed)
    assert result.message.content == "answer"
    assert projections == [()]
    assert gateway.conversation.request.metadata["provider_tools"] == [{"type": "function"}]
    assert session.messages[-1].content == "answer"


class RecordingDiagnostics(NullDiagnosticSink):
    """Collect diagnostics for fallback assertions"""

    def __init__(self):
        """Initialize recorded events"""
        self.records = []

    def record(self, *, level, event_name, message, values):
        """Record one diagnostic event"""
        self.records.append((level, event_name, message))


class ScriptedConversation(FakeConversation):
    """Capture request snapshots and execute scripted responses"""

    def __init__(self, *, outcomes, emit_partial):
        """Store outcomes and captured requests"""
        self.outcomes = list(outcomes)
        self.requests = []
        self.retry_policies = []
        self.emit_partial = emit_partial

    async def events(self, *, request):
        """Emit partial output before failures or complete successfully"""
        self.requests.append(deepcopy(request.native_messages))
        self.retry_policies.append(request.retry_on_error)
        outcome = self.outcomes.pop(0)

        if isinstance(outcome, BaseException):
            if self.emit_partial:
                yield TextDelta(text="partial")
                yield ReasoningDelta(text="old reasoning")

            raise outcome

        yield Completed(message=None, metadata={"text": "answer"})


def make_invoker(*, outcomes, describer=None, mode="fallback", emit_partial=True):
    """Build an invocation service with a scripted transport"""
    gateway = FakeGateway()
    gateway.conversation = ScriptedConversation(outcomes=outcomes, emit_partial=emit_partial)
    session = ApiSession(provider_id="sample", model_id="model", gateway=gateway)
    diagnostics = RecordingDiagnostics()
    invoker = ModelInvocationService(
        session=session, diagnostics=diagnostics, cache=ResultCache(),
        read_images=lambda **kwargs: [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}],
        sanitize=lambda **kwargs: kwargs["text"], prune_options=lambda **kwargs: {},
        describe_images=describer, image_mode=mode,
    )
    return invoker, session, gateway.conversation, diagnostics


def has_images(*, messages):
    """Check whether any neutral message contains an image part"""
    return any(
        isinstance(message.content, list)
        and any(part.get("type") == "image_url" for part in message.content)
        for message in messages
    )


def test_image_fallback_retries_with_prompt_extras_and_clears_partial_state():
    """Keep the full current request and use text-only history on the next turn"""
    calls = []

    async def describe(paths):
        """Return an image description and record the input"""
        calls.append(paths)
        return "a chart"

    invoker, session, conversation, diagnostics = make_invoker(outcomes=[ValueError("vision"), None, None], describer=describe)
    result = asyncio.run(invoker.send(text="caption", system_prompt="instructions", extras="temporary", images=["chart.png"]))
    asyncio.run(invoker.send(text="next"))
    assert calls == [["chart.png"]]
    assert conversation.retry_policies == [False, True, True]
    assert has_images(messages=conversation.requests[0])
    assert not has_images(messages=conversation.requests[1])
    assert not has_images(messages=conversation.requests[2])
    assert conversation.requests[1][0].content == "instructions"
    assert "caption" in str(conversation.requests[1][1].content)
    assert "a chart" in str(conversation.requests[1][1].content)
    from necli.application.prompts.runtime_events import format_runtime_event
    assert conversation.requests[1][-1].content == format_runtime_event("runtime_context", "temporary")
    assert conversation.requests[1][-1].additional_kwargs["synthetic"] is True
    assert result["raw_text"] == "answer"
    assert result["reasoning_content"] == ""
    assert session.image_description_cache["chart.png"] == "a chart"
    assert all("[Error:" not in str(message.content) for message in session.messages)
    assert any(event == "API image fallback" for _, event, _ in diagnostics.records)


@pytest.mark.parametrize("emit_partial", [True, False])
def test_image_failure_without_describer_preserves_error_and_partial_response(emit_partial):
    """Propagate the original failure without a description collaborator"""
    error = ValueError("vision")
    invoker, session, conversation, _ = make_invoker(outcomes=[error], emit_partial=emit_partial)

    with pytest.raises(expected_exception=ValueError) as captured:
        asyncio.run(invoker.send(text="caption", images=["chart.png"]))

    assert captured.value is error
    assert len(conversation.requests) == 1
    assert conversation.retry_policies == [True]
    assert has_images(messages=session.messages)
    assert session.image_description_cache == {}

    if emit_partial:
        assert session.messages[-1].content == "partial"
    else:
        assert session.messages[-1].content == "[Error: ValueError]"


@pytest.mark.parametrize("emit_partial", [True, False])
def test_image_description_failure_surfaces_helper_error_and_chains_main_error(emit_partial):
    """Expose the helper failure while retaining the main error and partial response"""
    async def describe(paths):
        """Fail the auxiliary description request"""
        assert paths == ["chart.png"]
        raise RuntimeError("helper")

    error = ValueError("vision")
    invoker, session, conversation, diagnostics = make_invoker(outcomes=[error], describer=describe, emit_partial=emit_partial)

    with pytest.raises(expected_exception=RuntimeError) as captured:
        asyncio.run(invoker.send(text="caption", images=["chart.png"]))

    assert str(object=captured.value) == "helper"
    assert captured.value.__cause__ is error
    assert len(conversation.requests) == 1

    if emit_partial:
        assert session.messages[-1].content == "partial"
    else:
        assert session.messages[-1].content == "[Error: RuntimeError]"

    assert has_images(messages=session.messages)
    assert session.image_description_cache == {}
    assert any(level == "warning" and event == "API image fallback" and "RuntimeError: helper" in message for level, event, message in diagnostics.records)


@pytest.mark.parametrize("emit_partial", [True, False])
@pytest.mark.parametrize("outcome", [RuntimeError("retry"), asyncio.CancelledError()])
def test_image_fallback_failure_or_cancellation_persists_only_retry_partial(outcome, emit_partial):
    """Preserve the retry partial exactly once and propagate its terminal error"""
    async def describe(paths):
        """Return a replacement description"""
        assert paths == ["chart.png"]
        return "a chart"

    invoker, session, conversation, _ = make_invoker(outcomes=[ValueError("vision"), outcome], describer=describe, emit_partial=emit_partial)

    with pytest.raises(expected_exception=type(outcome)) as captured:
        asyncio.run(invoker.send(text="caption", images=["chart.png"]))

    if not isinstance(outcome, asyncio.CancelledError):
        assert captured.value is outcome

    assert len(conversation.requests) == 2
    if isinstance(outcome, asyncio.CancelledError):
        if emit_partial:
            assert len(session.messages) == 3
            assert session.messages[-2].content == "partial"
            assert session.messages[-1].content.startswith("[NECLI EVENT: response_interrupted]")
        else:
            assert len(session.messages) == 1
    else:
        assert len(session.messages) == 2
        assert session.messages[-1].content == ("partial" if emit_partial else "[Error: RuntimeError]")


@pytest.mark.parametrize("mode", ["all", "fallback"])
@pytest.mark.parametrize("branch", ["normal", "notification", "tools"])
def test_image_descriptions_persist_for_normal_notification_and_tool_requests(branch, mode):
    """Persist descriptions for normal, notification and pending tool-result requests"""
    async def describe(paths):
        """Return a description for the current photo"""
        assert paths == ["chart.png"]
        return "a chart"

    outcomes = [None]

    if mode == "fallback":
        outcomes.insert(0, ValueError("vision"))

    invoker, session, conversation, _ = make_invoker(outcomes=outcomes, describer=describe, mode=mode)
    kwargs = {"text": "caption", "images": ["chart.png"], "persist_text": "saved caption"}

    if branch == "tools":
        session.messages.append(AIMessage(content="", tool_calls=[{"id": "call-1", "name": "shell", "args": {}}]))
        kwargs["tool_results"] = [{"name": "shell", "output": "done", "execution_record": {"call": {"id": "call-1"}}}]
    elif branch == "notification":
        kwargs["background_notifications"] = [BackgroundTaskNotification(task_id="t", source_tool_call_id="c", status="done", exit_code=0, elapsed_seconds=1, command="pwd", cwd="/", output="ok")]

    asyncio.run(invoker.send(**kwargs))
    assert not has_images(messages=conversation.requests[-1])
    description_block = "<image_descriptions>\na chart\n</image_descriptions>"
    assert any(
        isinstance(message.content, str) and description_block in message.content
        or isinstance(message.content, list) and {"type": "text", "text": description_block} in message.content
        for message in conversation.requests[-1]
    )
    assert any("a chart" in str(message.content) for message in session.messages)
    assert session.image_description_cache["chart.png"] == "a chart"

    if branch != "tools":
        assert any("caption" in str(object=message.content) for message in session.messages)

    if mode == "all" and branch != "tools":
        assert any("saved caption" in str(object=message.content) for message in session.messages)
