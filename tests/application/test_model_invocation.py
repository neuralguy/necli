from __future__ import annotations

import asyncio

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_access import ApplicationModelAccess
from necli.application.model_invocation import ApplicationModelConversation, ModelInvocationService
from necli.application.history_mapper import restore_api_session_history
from necli.bootstrap.session import create_session_service
from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, SystemMessage
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, TextDelta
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


def test_invocation_streams_cumulative_text_and_persists_messages():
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
