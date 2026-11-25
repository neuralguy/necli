from types import SimpleNamespace

import pytest

from necli.application.agent.interactive_services import InteractiveServices
from necli.application.conversation import ApiSession
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.history_mapper import (
    close_pending_native_tool_calls,
    restore_api_session_history,
)
from necli.application.sessions.compression import CompressionService
from necli.application.sessions.service import SessionService, restore_session, snapshot_session
from necli.application.sessions.session import Session, iter_assistant_usage
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.core.models.provider_messages import AIMessage, ToolMessage
from necli.core.models.session import Message, SessionSnapshot


class Tokens:
    """Record deterministic token-counting requests"""

    def __init__(self):
        """Initialize recorded calls"""
        self.calls = []

    def count(self, *, text: str, model: str = "") -> int:
        """Count whitespace-delimited words"""
        self.calls.append((text, model))
        return len(text.split())


class Pricing:
    """Provide deterministic model pricing"""

    def get_pricing(self, *, model: str):
        """Return fixed input and output prices"""
        return 1.0, 2.0


class Repository:
    """Store snapshots without infrastructure imports"""

    def __init__(self):
        """Initialize saved snapshots"""
        self.snapshots = {}

    def save(self, *, snapshot):
        """Store a snapshot by identity"""
        self.snapshots[snapshot.session_id] = snapshot

    def load(self, *, session_id):
        """Look up a saved snapshot"""
        return self.snapshots.get(session_id)

    def append_events(self, *, session_id, events):
        """Apply incremental message events to the in-memory repository"""
        current = self.snapshots.get(session_id)
        messages = []
        metadata = {}

        if current is not None:
            messages.extend(current.messages)
            metadata.update(current.metadata)

        for event in events:
            if event["kind"] == "message":
                messages.append(Message.from_dict(d=event["message"]))
                metadata.update(event["metadata"])

        metadata["journal_position"] = metadata.get("journal_position", 0) + len(events)
        self.snapshots[session_id] = SessionSnapshot(
            session_id=session_id, messages=tuple(messages), metadata=metadata,
        )
        return metadata["journal_position"]

    def rename(self, *, session_id, user_text):
        """Produce a distinct branch identity"""
        return f"{session_id}_branch"


class Conversation:
    """Expose explicit API state without task-local activation"""

    def __init__(self, *, session):
        """Store owned model state"""
        self.session = session
        self.closed = False

    def reset(self):
        """Clear owned history"""
        self.session.messages.clear()

    def activate(self):
        """Reject ambient activation"""
        raise AssertionError("frontend workflow must use explicit state")

    async def close(self):
        """Record resource closure"""
        self.closed = True


def make_service(*, token_counter):
    """Build application persistence using independent collaborators"""
    return SessionService(repository=Repository(), pricing=Pricing(), token_counter=token_counter)


def make_run(*, session):
    """Build a frontend-shaped run around explicit conversation state"""
    api_session = ApiSession(provider_id="sample", model_id="model", gateway=SimpleNamespace())
    conversation = Conversation(session=api_session)
    run = SimpleNamespace(
        session=session,
        conversation=conversation,
        model=ModelSelection(provider_id="sample", model_id="model"),
        mode=AgentMode.AGENT,
        context=SimpleNamespace(interrupted=False, hard_interrupted=False, plan=None, plan_service=None),
    )
    run.replace_session = lambda *, session: setattr(run, "session", session)
    run.replace_conversation = lambda *, conversation: setattr(run, "conversation", conversation)
    return run


def test_token_accounting_counts_messages_and_compressed_history():
    """Exercise message and summary estimation"""
    tokens = Tokens()
    session = Session(pricing=Pricing(), token_counter=tokens)
    session.add_user_message(content="first question", model="model")
    session.add_assistant_message(content="first answer", model="model")
    CompressionService(session=session).compress_reset(
        compressed_text="short summary", model="model"
    )
    assert session.active_compression_tokens == 2
    session.add_user_message(content="next question", model="model")
    session.add_assistant_message(content="next answer", model="model")
    assert list(session.assistant_usage())[-1][1:3] == (4, 2)
    session.add_system_message(content="system", model="model")
    session.add_tool_result(content="tool output", model="model")
    session.add_worked_message(content="done", model="model")
    session.add_tool_call_message(content="call", model="model")
    assert {text for text, model in tokens.calls} >= {
        "first question",
        "first answer",
        "short summary",
        "system",
        "tool output",
        "done",
        "call",
    }
    measured = session.add_assistant_message(
        content="measured output", model="model", usage={"input": 20, "output": 7}
    )
    assert measured.tokens == 7
    assert ("measured output", "model") not in tokens.calls
    rows = [
        ("1", 0, "user", 3, "model", None),
        ("2", 1, "assistant", 2, "model", None),
        ("3", 2, "user", 4, "model", None),
        ("4", 3, "assistant", 5, "model", None),
    ]
    assert list(
        iter_assistant_usage(
            rows=rows, token_counter=tokens, compressions=[(1, "2", "summary text")]
        )
    )[-1][1:3] == (6, 5)


def test_assistant_usage_updates_provider_and_cache_tokens():
    """Record normalized stream token usage using persisted session keys"""
    session = Session(pricing=Pricing(), token_counter=Tokens())
    message = session.add_assistant_message(
        content="answer", model="model", usage={"input": 13, "output": 7, "cache_read": 5}
    )
    assert message.usage == {"input": 13, "output": 7, "cache_read": 5}
    assert message.tokens == 7
    assert session.last_provider_input == 13
    assert session.cache_read_tokens == 5


@pytest.mark.parametrize("text", ["answer", "", "   "])
def test_interactive_save_assistant_maps_canonical_usage_to_session(text):
    """Persist canonical usage for textual and textless model responses"""
    session = Session(pricing=Pricing(), token_counter=Tokens())
    services = object.__new__(InteractiveServices)
    services.adapter = SimpleNamespace(session=session, model="model")
    services.clean = lambda *, text: text
    services.append_assistant(
        response=AIMessage(
            content="answer",
            usage_metadata={
                "input_tokens": 13,
                "output_tokens": 7,
                "cache_read_tokens": 5,
            },
        )
    )

    message = services.save_assistant(text=text)

    assert message.content == text
    assert session.input_tokens == 13
    assert message.usage == {"input": 13, "output": 7, "cache_read": 5}
    assert session.last_provider_input == 13
    assert session.output_tokens == 7
    assert session.cache_read_tokens == 5


def test_snapshot_restores_explicit_collaborators():
    """Verify persistence excludes live dependencies"""
    session = Session(pricing=Pricing(), token_counter=Tokens())
    session.add_user_message(content="question", model="model")
    snapshot = snapshot_session(session=session)
    assert "token_counter" not in snapshot.metadata
    assert "accounting" not in snapshot.metadata
    tokens = Tokens()
    restored = restore_session(snapshot=snapshot, pricing=Pricing(), token_counter=tokens)
    assert restored.token_counter is tokens
    restored.add_assistant_message(content="answer", model="model")
    assert tokens.calls == [("answer", "model")]
    summary = restored.summary()
    assert summary["created_at"] == session.created_at
    assert snapshot.messages[0] is not restored.messages[0]


def test_service_creation_and_load_use_injected_counter():
    """Verify aggregate restoration injection"""
    tokens = Tokens()
    service = make_service(token_counter=tokens)
    session = service.create(working_dir="/work")
    session.add_user_message(content="question")
    service.save(session=session)
    loaded = service.load(session_id=session.id)
    assert loaded.token_counter is tokens
    assert loaded.working_dir == "/work"
    assert service.load(session_id="missing") is None


def test_history_and_pending_calls_use_explicit_api_session():
    """Exercise canonical replay and call closure"""
    session = Session(pricing=Pricing(), token_counter=Tokens())
    session.add_user_message(content="question")
    session.add_tool_call_message(
        tool_calls=[{"name": "read", "args": {"path": "file"}, "id": "call"}]
    )
    session.add_tool_result(
        content="result",
        tool_results=[
            {
                "name": "read",
                "output": "result",
                "source_call_id": "call",
                "execution_record": {"call": {"id": "call"}},
            }
        ],
    )
    api_session = ApiSession(provider_id="sample", model_id="model", gateway=SimpleNamespace())
    assert restore_api_session_history(session=session, api_session=api_session) == 3
    assert isinstance(api_session.messages[-1], ToolMessage)
    assert api_session.messages[-1].additional_kwargs["execution_record"]["call"]["id"] == "call"
    api_session.messages.append(
        AIMessage(content="", tool_calls=[{"id": "pending", "name": "read", "args": {}}])
    )
    assert close_pending_native_tool_calls(api_session=api_session, reason="cancelled") == 1
    assert api_session.messages[-1].tool_call_id == "pending"
    assert api_session.messages[-1].content == "(skipped: cancelled)"
    assert close_pending_native_tool_calls(api_session=api_session) == 0


@pytest.mark.asyncio
async def test_frontend_branch_switch_compress_and_new_chat():
    """Exercise branching, switching, compression, and reset"""
    service = make_service(token_counter=Tokens())
    source = service.create(working_dir="/work")
    source.add_user_message(content="question")
    source.add_assistant_message(content="answer", model="model")
    run = make_run(session=source)
    invalidations = []
    frontend = FrontendSessionService(
        session_service=service,
        invalidate_model_callback=lambda: invalidations.append(run.conversation.session),
    )
    branch = await frontend.branch(agent_run=run, session=source)
    assert branch.messages[0] is not source.messages[0]
    assert [message.content for message in run.conversation.session.messages] == [
        "question",
        "answer",
    ]
    loaded = await frontend.switch_session(agent_run=run, session_id=branch.id)
    await frontend.compress(agent_run=run, session=loaded, compressed_text="summary")
    from necli.application.prompts.runtime_events import format_runtime_event
    assert [message.content for message in run.conversation.session.messages] == [format_runtime_event("compressed_context", "summary")]
    assert invalidations == [run.conversation.session]
    assert len(loaded.messages) == 2
    await frontend.new_chat(agent_run=run)
    assert run.conversation.session.messages == []


@pytest.mark.asyncio
async def test_compression_failure_restores_history_without_activation():
    """Verify rollback replay"""
    service = make_service(token_counter=Tokens())
    session = service.create()
    session.add_user_message(content="question")
    session.add_assistant_message(content="answer")
    run = make_run(session=session)

    def fail():
        """Fail the injected invalidation operation"""
        raise RuntimeError("invalidation failed")

    frontend = FrontendSessionService(session_service=service, invalidate_model_callback=fail)

    with pytest.raises(RuntimeError, match="invalidation failed"):
        await frontend.compress(agent_run=run, session=session, compressed_text="summary")

    assert session.compressions == []
    assert [message.content for message in run.conversation.session.messages] == [
        "question",
        "answer",
    ]
    assert service.load(session_id=session.id).compressions == []


@pytest.mark.asyncio
async def test_frontend_model_replacement_replays_history_and_notifies_callbacks():
    """Exercise explicit model replacement and callbacks"""
    session = Session(pricing=Pricing(), token_counter=Tokens())
    session.add_user_message(content="question")
    run = make_run(session=session)
    old = run.conversation
    new = Conversation(
        session=ApiSession(provider_id="sample", model_id="next", gateway=SimpleNamespace())
    )
    run.runtime = SimpleNamespace(model_gateway=SimpleNamespace(open=lambda *, selection: new))
    invalidations = []
    labels = []
    modes = []
    runtime = FrontendRuntimeService(
        agent_run=run,
        invalidate_model_callback=lambda: invalidations.append(run.conversation.session),
        on_model_changed=lambda *, model_label: labels.append(model_label),
        on_mode_changed=lambda *, mode: modes.append(mode),
    )
    await runtime.activate_model(provider_id="sample", model_id="next")
    run.context.api_session = new.session
    run.context.prompt_builder = SimpleNamespace(mode_switch_notice=lambda *, mode: f"Mode: {mode.value}")
    runtime.invalidate_model()
    runtime.set_mode(mode="planning")
    assert new.session.messages[-1].content == "question"
    assert session.messages[-1].content == "question"
    assert old.closed
    assert run.conversation is new
    assert [message.content for message in new.session.messages] == ["question"]
    assert invalidations == [new.session]
    assert labels == ["model"]
    assert modes == ["planning"]
