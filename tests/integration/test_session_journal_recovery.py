import json
from unittest.mock import Mock, patch

import pytest

import necli.infrastructure.persistence.sessions as persistence
from necli.application.conversation import ApiSession
from necli.application.history_mapper import restore_api_session_history
from necli.application.sessions.compression import CompressionService
from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.application.sessions.transcript import serialize_tool_result
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import (
    ModelResponseReceived,
    StreamChunkReceived,
    StreamLifecycleEvent,
    ToolCheckpoint,
)
from necli.core.models.provider_messages import ToolMessage
from necli.core.models.session import ArchivedMessage
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.configuration.data_cleanup import _is_empty_session_dir
from necli.infrastructure.persistence.session_journal import read_events
from necli.infrastructure.providers.pricing import ModelPricingCatalog


class CharacterCounter:
    """Count characters without external tokenizer resources"""

    def count(self, *, text, model=""):
        """Return a deterministic token estimate"""
        return len(text)


@pytest.fixture
def service(tmp_path):
    """Compose the real aggregate and filesystem repository"""
    return create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=CharacterCounter())


def test_messages_survive_without_full_save_and_journal_compacts(service):
    """Persist every message while keeping the archive unchanged until a full save"""
    session = service.create(working_dir="/project")
    session.add_user_message(content="question")
    directory = service.location(session=session)
    original = (directory / "history.json").read_bytes()
    session.add_assistant_message(content="progress", reasoning="reason")
    session.add_system_message(content="continue")
    assert (directory / "history.json").read_bytes() == original
    loaded = service.load(session_id=session.id)
    assert [message.content for message in loaded.messages] == ["question", "progress", "continue"]
    assert service.list_sessions()[0]["id"] == session.id
    assert not _is_empty_session_dir(path=directory)
    service.save(session=session)
    assert list(read_events(directory=directory)) == []
    assert [message.content for message in service.load(session_id=session.id).messages] == ["question", "progress", "continue"]


def test_individual_results_and_unknown_calls_restore_model_context(service):
    """Keep one finished tool while another call has no known outcome"""
    session = service.create()
    session.add_user_message(content="work")
    recorder = TypedEventRecorder(session=session, append_event=service.append_event)
    calls = [ToolCall(id="first", tool_name="shell", command="pwd", args={"command": "pwd"}), ToolCall(id="second", tool_name="shell", command="sleep", args={"command": "sleep 100"})]
    recorder.emit(event=StreamLifecycleEvent(kind="started", model="sample"))
    recorder.emit(event=ModelResponseReceived(text="working", usage={"input_tokens": 17, "output_tokens": 7}, calls=tuple({"id": call.id, "name": call.tool_name, "args": call.args} for call in calls)))
    recorder.emit(event=ToolCheckpoint(call=calls[0]))
    recorder.emit(event=ToolCheckpoint(call=calls[0], result=ToolResult(name="shell", status="ok", output="/project\n", command="pwd")))
    recorder.emit(event=ToolCheckpoint(call=calls[1]))
    loaded = service.load(session_id=session.id)
    assert [message.content for message in loaded.messages if message.role == "assistant"] == ["working"]
    assert loaded.messages[1].usage == {"input": 17, "output": 7, "cache_read": 0}
    assert loaded.messages[1].tokens == 7
    api = ApiSession(provider_id="sample", model_id="sample", gateway=Mock())
    restore_api_session_history(session=loaded, api_session=api)
    results = [message for message in api.messages if isinstance(message, ToolMessage)]
    assert [(message.tool_call_id, message.content) for message in results] == [("first", "$ pwd\n/project"), ("second", "$ shell [exit 1]\nInterrupted by process termination. Execution outcome is unknown. Do not retry automatically")]
    service.save(session=loaded)
    assert [message.to_dict() for message in service.load(session_id=session.id).messages] == [message.to_dict() for message in loaded.messages]


def test_stream_checkpoints_are_throttled_and_marked_interrupted(service):
    """Save changed text and reasoning only after the checkpoint interval"""
    session = service.create()
    session.add_user_message(content="work")
    recorder = TypedEventRecorder(session=session, append_event=service.append_event)

    with patch(target="necli.application.sessions.event_recorder.time.monotonic", side_effect=[0, 5, 10, 15, 20]):
        recorder.emit(event=StreamLifecycleEvent(kind="started", model="sample"))
        recorder.emit(event=StreamChunkReceived(text="first"))
        recorder.emit(event=StreamChunkReceived(text="thinking", kind="reasoning"))
        recorder.emit(event=StreamChunkReceived(text="second"))
        recorder.emit(event=StreamChunkReceived(text="final partial"))

    events = list(read_events(directory=service.location(session=session)))
    assert [event["text"] for event in events if event["kind"] == "stream"] == ["first", "final partial"]
    loaded = service.load(session_id=session.id)
    assert loaded.messages[-1].content == "final partial\n\n[Interrupted]"
    assert loaded.messages[-1].reasoning == "thinking"
    loaded.add_user_message(content="continue")
    loaded.add_assistant_message(content="complete")
    assert [message.content for message in service.load(session_id=session.id).messages] == ["work", "final partial\n\n[Interrupted]", "continue", "complete"]


def test_torn_final_record_keeps_prior_history_and_allows_new_writes(service):
    """Recover committed lines and truncate only the incomplete final record"""
    session = service.create()
    session.add_user_message(content="work")
    journal = service.location(session=session) / "journal.jsonl"

    with journal.open(mode="ab") as stream:
        stream.write(b'{"kind":"message","broken":')

    assert [event["kind"] for event in read_events(directory=service.location(session=session))] == ["message"]
    session.add_assistant_message(content="next")
    assert [message.content for message in service.load(session_id=session.id).messages] == ["work", "next"]


def test_compression_and_snapshot_replay_are_idempotent(service):
    """Keep compression boundaries and avoid duplicates if compaction was interrupted"""
    session = service.create()
    session.add_user_message(content="old")
    session.add_assistant_message(content="answer")
    journal = service.location(session=session) / "journal.jsonl"
    original = journal.read_bytes()
    CompressionService(session=session).compress_reset(compressed_text="summary", model="sample")
    service.save(session=session)
    journal.write_bytes(data=original)
    loaded = service.load(session_id=session.id)
    assert loaded.latest_compression.summary == "summary"
    assert [message.content for message in loaded.messages] == ["old", "answer"]
    loaded.add_user_message(content="new")
    assert service.load(session_id=session.id).messages[-1].content == "new"


def test_switching_session_does_not_write_into_previous_history(service):
    """Retarget tool activity while leaving the previous conversation unchanged"""
    first = service.create()
    first.add_user_message(content="first")
    second = service.create()
    second.add_user_message(content="second")
    recorder = TypedEventRecorder(session=first, append_event=service.append_event)
    recorder.replace_session(session=second)
    recorder.emit(event=ModelResponseReceived(text="second progress"))
    assert [message.content for message in service.load(session_id=first.id).messages] == ["first"]
    assert [message.content for message in service.load(session_id=second.id).messages] == ["second", "second progress"]


def test_search_refreshes_incremental_history_without_full_save(service):
    """Index committed journal messages and refresh after another append"""
    session = service.create()
    session.add_user_message(content="needle question")
    repository = service.repository
    first = repository.search(query="needle", exclude_session_id="other", date_from=None, date_to=None, limit=20, offset=0)
    assert len(first.matches) == 1
    session.add_assistant_message(content="needle answer")
    second = repository.search(query="needle", exclude_session_id="other", date_from=None, date_to=None, limit=20, offset=0)
    assert len(second.matches) == 2


def test_snapshot_between_tool_results_retains_only_unfinished_activity(service):
    """Keep completed and pending calls when a full save occurs inside a batch"""
    session = service.create()
    session.add_user_message(content="work")
    recorder = TypedEventRecorder(session=session, append_event=service.append_event)
    call = ToolCall(id="pending", command="pwd", args={"command": "pwd"})
    recorder.emit(event=ToolCheckpoint(call=call))
    service.save(session=session)
    assert [event["kind"] for event in read_events(directory=service.location(session=session))] == ["tool_started"]
    recorder.emit(event=ToolCheckpoint(call=call, result=ToolResult(name="shell", status="ok", output="/project", command="pwd")))
    session.add_tool_call_message(tool_calls=[{"id": "pending", "name": "shell", "args": {"command": "pwd"}}])
    session.add_tool_result(content="", tool_results=[{"name": "shell", "status": "ok", "output": "/project", "source_call_id": "pending"}])
    service.save(session=session)
    assert list(read_events(directory=service.location(session=session))) == []
    assert len(service.load(session_id=session.id).messages) == 3


def test_legacy_messages_without_ids_still_load(service):
    """Retain the existing migration contract for older archive messages"""
    session = service.create()
    session.add_user_message(content="legacy")
    service.save(session=session)
    history = service.location(session=session) / "history.json"
    data = json.loads(s=history.read_text(encoding="utf-8"))
    data["messages"][0].pop("id")
    history.write_text(data=json.dumps(obj=data), encoding="utf-8")
    assert service.load(session_id=session.id).messages[0].content == "legacy"


def test_archive_commit_before_failed_journal_cleanup_recovers_without_reexecution(service, monkeypatch):
    """Deduplicate archived tool results when the process stops before journal cleanup"""
    session = service.create()
    session.add_user_message(content="work")
    recorder = TypedEventRecorder(session=session, append_event=service.append_event)
    call = ToolCall(id="archived-call", tool_name="shell", command="pwd", args={"command": "pwd"})
    recorder.emit(event=ToolCheckpoint(call=call))
    result = ToolResult(name="shell", status="ok", output="/project", source_call_id=call.id)
    recorder.emit(event=ToolCheckpoint(call=call, result=result))
    session.add_tool_call_message(tool_calls=[{"id": call.id, "name": "shell", "args": call.args}])
    session.add_tool_result(content="/project", tool_results=[serialize_tool_result(result=result)])
    CompressionService(session=session).compress_reset(compressed_text="summary")

    with monkeypatch.context() as context:
        context.setattr(target=persistence, name="compact_events", value=Mock(side_effect=OSError("interrupted cleanup")))

        with pytest.raises(expected_exception=OSError, match="interrupted cleanup"):
            service.save(session=session)

    loaded = service.load(session_id=session.id)
    assert len(loaded.messages) == 3
    assert all(isinstance(message, ArchivedMessage) for message in loaded.messages)
    assert loaded.messages[-1].tool_results[0]["output"] == "/project"
    assert loaded.latest_compression.summary == "summary"
    assert list(read_events(directory=service.location(session=loaded))) == []


def test_recording_failure_prevents_silent_progress(service):
    """Propagate storage errors rather than pretending history was saved"""
    session = service.create()

    with patch.object(target=service.repository, attribute="append_event", side_effect=OSError("disk full")):
        with pytest.raises(expected_exception=OSError, match="disk full"):
            session.add_user_message(content="work")

    assert session.messages[0].content == "work"
