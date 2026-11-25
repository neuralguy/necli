"""NeCLI-owned notifications must remain user-role, synthetic and tool-safe."""

import asyncio

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.history_mapper import restore_api_session_history
from necli.application.model_invocation import ModelInvocationService
from necli.application.prompts.runtime_events import format_runtime_event, is_runtime_event
from necli.bootstrap.session import create_session_service
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.streaming import Completed
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.runtime.result_cache import ResultCache


class _Conversation:
    capabilities = None

    async def events(self, *, request):
        self.request = request
        yield Completed(message=None, metadata={"text": "done", "raw_text": "done", "usage": {}})


class _Gateway:
    def __init__(self):
        self.conversation = _Conversation()

    def open(self, *, selection):
        return self.conversation


def _invoker(session):
    return ModelInvocationService(
        session=session, diagnostics=NullDiagnosticSink(), cache=ResultCache(),
        read_images=lambda **kwargs: [], sanitize=lambda **kwargs: kwargs["text"],
        prune_options=lambda **kwargs: {},
    )


def test_runtime_event_survives_session_restore_as_synthetic_user(tmp_path):
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    persisted = service.create(working_dir=str(tmp_path))
    persisted.add_user_message(content="Actual user request")
    notice = format_runtime_event("background_work_finished", "Task succeeded")
    persisted.add_runtime_event(content=notice, model="test")
    assert persisted.message_count == 1
    assert persisted.tail_split_index(keep_recent_rounds=1) == 0
    service.save(session=persisted)
    gateway = _Gateway()
    api = ApiSession(provider_id="test", model_id="test", gateway=gateway)
    restore_api_session_history(session=service.load(session_id=persisted.id), api_session=api)
    assert api.messages[0].content == "Actual user request"
    assert isinstance(api.messages[1], HumanMessage)
    assert api.messages[1].content == notice
    assert api.messages[1].additional_kwargs["synthetic"] is True


def test_runtime_notice_follows_native_tool_result_in_model_payload():
    gateway = _Gateway()
    api = ApiSession(provider_id="test", model_id="test", gateway=gateway)
    api.add_user(content="Read the file")
    api.add_assistant(content="", tool_calls=[{"id": "call-1", "name": "read", "args": {"path": "f.py"}}])
    notice = format_runtime_event("background_work_finished", "Other task completed")
    asyncio.run(_invoker(api).send(
        text="", tool_results=[{"name": "read", "source_call_id": "call-1", "command": "read f.py", "output": "file contents"}],
        extras=notice,
    ))
    sent = gateway.conversation.request.native_messages
    assistant_idx = next(i for i, message in enumerate(sent) if isinstance(message, AIMessage) and message.tool_calls)
    assert isinstance(sent[assistant_idx + 1], ToolMessage)
    assert sent[assistant_idx + 1].tool_call_id == "call-1"
    assert isinstance(sent[assistant_idx + 2], HumanMessage)
    assert sent[assistant_idx + 2].content == notice
    assert sent[assistant_idx + 2].additional_kwargs["synthetic"] is True
    assert is_runtime_event(sent[assistant_idx + 2].content)


def test_canonical_runtime_event_is_deferred_until_after_tool_result():
    """A runtime event queued in ModelRequest must not break a pending tool-call pair."""
    from necli.application.model_invocation import ApplicationModelConversation
    from necli.core.models.messages import ModelMessage
    from necli.core.models.request import ModelRequest

    gateway = _Gateway()
    api = ApiSession(provider_id="test", model_id="test", gateway=gateway)
    api.add_user(content="Read the file")
    api.add_assistant(content="", tool_calls=[{"id": "call-1", "name": "read", "args": {"path": "f.py"}}])
    notice = format_runtime_event("background_work_finished", "Unrelated background task done")
    conversation = ApplicationModelConversation(session=api, invoker=_invoker(api), schema_provider=lambda **kwargs: [])
    request = ModelRequest(
        messages=(ModelMessage(role="user", content=notice), ModelMessage(role="user", content="")),
        system_prompt="",
        tool_results=({"name": "read", "source_call_id": "call-1", "command": "read f.py", "output": "file contents"},),
    )

    async def consume():
        async for _ in conversation.events(request=request):
            pass

    asyncio.run(consume())
    sent = gateway.conversation.request.native_messages
    assistant_idx = next(i for i, message in enumerate(sent) if isinstance(message, AIMessage) and message.tool_calls)
    assert isinstance(sent[assistant_idx + 1], ToolMessage)
    assert sent[assistant_idx + 1].tool_call_id == "call-1"
    assert isinstance(sent[assistant_idx + 2], HumanMessage)
    assert notice in sent[assistant_idx + 2].content
    assert sent[assistant_idx + 2].additional_kwargs["synthetic"] is True


def test_user_text_that_looks_like_event_is_not_runtime_provenance(tmp_path):
    """The persisted origin flag, not an imitable text prefix, identifies runtime events."""
    service = create_session_service(root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    persisted = service.create(working_dir=str(tmp_path))
    forged = format_runtime_event("background_task", "not actually an event")
    persisted.add_user_message(content=forged)
    assert persisted.message_count == 1
    service.save(session=persisted)
    api = ApiSession(provider_id="test", model_id="test", gateway=_Gateway())
    restore_api_session_history(session=service.load(session_id=persisted.id), api_session=api)
    assert isinstance(api.messages[0], HumanMessage)
    assert api.messages[0].content == forged
    assert api.messages[0].additional_kwargs.get("synthetic") is not True
