import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.subagents.activity import SubagentActivity
from necli.application.conversation import ApiSession
from necli.application.history_mapper import restore_api_session_history
from necli.application.sessions.compression import CompressionService
from necli.application.sessions.event_recorder import TypedEventRecorder
from necli.application.sessions.transcript import serialize_tool_result
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
)
from necli.core.models.archive import ArchivedMapping
from necli.core.models.provider_messages import AIMessage, ToolMessage
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import CompositeEventSink
from necli.infrastructure.persistence import session_journal, sessions
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.cli.commands.export import build_export_markdown
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from tests.integration.test_session_journal_recovery import CharacterCounter


def _service(*, root: Path):
    """Build a fresh owner for the same on-disk session store"""
    return create_session_service(root=root, pricing=ModelPricingCatalog(), token_counter=CharacterCounter())


def _record(*, service, session):
    """Bind the recorder to the same persistence boundary as a real run"""
    return TypedEventRecorder(session=session, append_event=service.append_event, save_session=service.save)


def _usage(*, index: int = 0, iteration: int = 0, model: str = "gpt-5.6-sol", run: str = "one") -> SubagentProgressEvent:
    """Create one billed worker response with separate cached input"""
    return SubagentProgressEvent(run_id=run, index=index, kind="usage", iteration=iteration, model_label=model, usage={"input_tokens": 240, "output_tokens": 60, "cache_read_tokens": 120})


def _call(*, path: str) -> ToolCall:
    """Create distinct invocations with the same provider call ID"""
    return ToolCall(id="reused", command="", tool_name="read", args={"path": path})


def _materialize(*, session) -> list[dict]:
    """Compare observable worker histories whether or not the payload is archived"""
    records = []

    for worker in session.subagent_activity:
        records.append({"run_id": worker["run_id"], "index": worker["index"], "model": worker["model"], "input_tokens": worker["input_tokens"], "output_tokens": worker["output_tokens"], "cache_read_tokens": worker["cache_read_tokens"], "calls": worker["calls"]})

    return records


def _totals(*, session) -> tuple[int, int, int]:
    """Return billed input, output and cache-read counts for the session"""
    return session.subagent_input_tokens, session.subagent_output_tokens, session.subagent_cache_read_tokens


@pytest.mark.parametrize("finished", [False, True], ids=["start-only", "result"])
def test_worker_tool_checkpoint_survives_torn_tail_without_model_context(tmp_path, monkeypatch, finished):
    """Recover arguments and timestamps without converting a worker call into a model message"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="Inspect the project")
    service.save(session=session)
    recorder = _record(service=service, session=session)
    directory = service.location(session=session)
    history = directory / "history.json"
    original = history.read_bytes()
    clock = iter((10.0, 20.0))
    monkeypatch.setattr("necli.application.sessions.event_recorder.time", SimpleNamespace(time=lambda: next(clock)))
    call = _call(path="input.txt")
    recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_started", call=call, model_label="gpt-5.6-sol"))
    result = ToolResult(name="read", status="ok", output="file contents")
    expected = {"id": "reused", "name": "read", "args": {"path": "input.txt"}, "started_at": 10.0, "finished_at": None, "result": None}

    if finished:
        recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_finished", call=call, result=result))
        expected.update(finished_at=20.0, completion_order=0, result=serialize_tool_result(result=result))

    service.get_statistics()
    assert history.read_bytes() == original
    call.args["path"] = "edited after start"
    journal = directory / "journal.jsonl"

    with journal.open(mode="ab") as stream:
        stream.write(b'{"kind":"subagent_tool_finished",')

    reopened = _service(root=tmp_path)
    restored = reopened.load(session_id=session.id)
    assert restored.subagent_activity[0]["calls"] == [expected]
    assert [message.content for message in restored.messages] == ["Inspect the project"]
    api = ApiSession(provider_id="sample", model_id="sample", gateway=Mock())
    restore_api_session_history(session=restored, api_session=api)
    assert [(message.content, message.tool_calls) for message in api.messages if isinstance(message, AIMessage)] == []
    assert [message.content for message in api.messages if isinstance(message, ToolMessage)] == []
    assert list(session_journal.read_events(directory=directory)) == []
    assert _materialize(session=reopened.load(session_id=session.id)) == _materialize(session=restored)


def test_thirty_workers_share_journal_batches_without_delaying_live_progress(tmp_path, monkeypatch):
    """Synchronize one batch per ten records and replay only the committed prefix"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    service.save(session=session)
    directory = service.location(session=session)
    first_position = session.journal_position
    recorder = _record(service=service, session=session)
    real_sync = session_journal.os.fsync
    synced = []
    forwarded = []

    def observe_sync(fd):
        """Capture the complete journal visible at each sync"""
        synced.append([event["position"] for event in session_journal.read_events(directory=directory)])
        real_sync(fd)

    def next_sink(*, event):
        """Observe each worker's usage without waiting for the batch"""
        assert session.subagent_activity[event.index]["input_tokens"] == 240
        forwarded.append(event.index)

    with monkeypatch.context() as context:
        context.setattr(target=session_journal.os, name="fsync", value=observe_sync)
        sink = CompositeEventSink(sinks=(recorder, SimpleNamespace(emit=next_sink)))

        for index in range(30):
            sink.emit(event=_usage(index=index))
            assert len(synced) == (index + 1) // 10

        assert forwarded == list(range(30))
        assert synced == [list(range(first_position + 1, first_position + size + 1)) for size in (10, 20, 30)]
        recorder.emit(event=_usage(iteration=1))
        assert len(synced) == 3

    reopened = _service(root=tmp_path)
    assert _totals(session=reopened.load(session_id=session.id)) == (7200, 1800, 3600)
    assert _totals(session=session) == (7440, 1860, 3720)
    session.pending_subagent_runs["one"] = {"task": {"id": "one", "status": "finished"}}
    asyncio.run(service.save_subagent_run(session=session, run_id="one"))
    assert _totals(session=reopened.load(session_id=session.id)) == (7440, 1860, 3720)


def test_failed_batch_sync_does_not_duplicate_worker_usage_on_save(tmp_path, monkeypatch):
    """Keep live progress pending until its journal commit succeeds"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    service.save(session=session)
    recorder = _record(service=service, session=session)
    directory = service.location(session=session)
    journal = directory / "journal.jsonl"
    before = journal.read_bytes()

    for index in range(9):
        recorder.emit(event=_usage(index=index))

    with monkeypatch.context() as context:
        context.setattr(target=session_journal.os, name="fsync", value=Mock(side_effect=OSError("disk full")))

        with pytest.raises(expected_exception=OSError, match="disk full"):
            recorder.emit(event=_usage(index=9))

    assert journal.read_bytes() == before
    assert _totals(session=session) == (2400, 600, 1200)
    assert service.get_statistics()["subagent_input_tokens"] == 2400
    assert [event["index"] for event in session_journal.read_events(directory=directory)] == list(range(10))
    assert _totals(session=_service(root=tmp_path).load(session_id=session.id)) == (2400, 600, 1200)


def test_published_worker_snapshot_deduplicates_usage_and_calls_before_cleanup(tmp_path, monkeypatch):
    """Recover a published snapshot when the old journal is still on disk"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    service.save(session=session)
    recorder = _record(service=service, session=session)
    call = _call(path="target")
    recorder.emit(event=_usage())
    recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_started", call=call))
    recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_finished", call=call, result=ToolResult(name="read", status="ok", output="stored")))
    directory = service.location(session=session)
    assert list(session_journal.read_events(directory=directory)) == []

    session.pending_subagent_runs["one"] = {"task": {"id": "one", "status": "finished"}}
    asyncio.run(service.save_subagent_run(session=session, run_id="one"))

    with monkeypatch.context() as context:
        context.setattr(target=sessions, name="_save_summary", value=Mock(side_effect=OSError("interrupted publication")))

        with pytest.raises(expected_exception=OSError, match="interrupted publication"):
            service.save(session=session)

    events = list(session_journal.read_events(directory=directory))
    assert [event["kind"] for event in events] == ["subagent_usage", "subagent_tool_started", "subagent_tool_finished", "subagent_run_finished"]
    assert events[1]["call"]["result"] is None
    assert events[2]["result"]["output"] == "stored"
    assert json.loads(s=(directory / "history.json").read_text(encoding="utf-8"))["subagent_input_tokens"] == 240
    assert json.loads(s=(directory / "summary.json").read_text(encoding="utf-8"))["subagent_input_tokens"] == 0
    reopened = _service(root=tmp_path)
    assert reopened.get_statistics()["subagent_input_tokens"] == 240
    assert reopened.list_sessions(fast=True)[0]["cumulative_tokens"] == 300
    restored = reopened.load(session_id=session.id)
    assert _totals(session=restored) == (240, 60, 120)
    assert _materialize(session=restored) == _materialize(session=session)
    assert build_export_markdown(session=restored) == build_export_markdown(session=session)
    assert list(session_journal.read_events(directory=directory)) == []
    assert isinstance(restored.subagent_activity[0], ArchivedMapping)
    assert restored.subagent_activity[0]["calls"][0]["result"]["output"] == "stored"


async def test_background_completion_survives_snapshot_before_live_publication(tmp_path, monkeypatch):
    """Keep the completion record when a newer full save has not seen its durable references"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    service.save(session=session)
    recorder = _record(service=service, session=session)
    recorder.emit(event=_usage())
    session.pending_subagent_runs["one"] = {
        "task": {"id": "one", "status": "finished", "results": [{"response": "complete result"}]},
        "terminal": {"run_id": "one", "name": "inspect", "buffers": [{"streaming_text": "complete log"}]},
    }
    published = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    append = service.repository.append_subagent_run

    def append_and_pause(**kwargs):
        """Pause delivery of durable references while the session keeps accepting updates"""
        archive = append(**kwargs)
        loop.call_soon_threadsafe(published.set)
        assert release.wait(timeout=5)
        return archive

    monkeypatch.setattr(target=service.repository, name="append_subagent_run", value=append_and_pause)
    checkpoint = asyncio.create_task(coro=service.save_subagent_run(session=session, run_id="one"))

    try:
        await asyncio.wait_for(fut=published.wait(), timeout=5)
        assert not checkpoint.done()
        assert session.task_runs == []
        session.add_user_message(content="message during publication")
        recorder.emit(event=_usage(run="another"))
        service.save(session=session)
        directory = service.location(session=session)
        assert [event["kind"] for event in session_journal.read_events(directory=directory)] == ["subagent_run_finished"]
    finally:
        release.set()
        await checkpoint

    restored = _service(root=tmp_path).load(session_id=session.id)
    assert [message.content for message in restored.messages] == ["work", "message during publication"]
    assert _totals(session=restored) == _totals(session=session) == (480, 120, 240)
    assert [run["id"] for run in restored.task_runs] == ["one"]
    assert restored.task_runs[0]["results"] == [{"response": "complete result"}]
    assert restored.subagent_runs[0]["buffers"][0]["streaming_text"] == "complete log"
    assert list(session_journal.read_events(directory=directory)) == []


async def test_failed_completion_does_not_publish_missing_archive(tmp_path, monkeypatch):
    """Report a write failure while preserving the already recorded worker progress"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    _record(service=service, session=session).emit(event=_usage())
    session.pending_subagent_runs["one"] = {"task": {"id": "one", "status": "finished"}}
    monkeypatch.setattr(target=sessions.SessionPayloads, name="write", value=Mock(side_effect=OSError("disk full")))

    with pytest.raises(expected_exception=OSError, match="disk full"):
        await service.save_subagent_run(session=session, run_id="one")

    restored = _service(root=tmp_path).load(session_id=session.id)
    assert _totals(session=restored) == (240, 60, 120)
    assert restored.task_runs == session.task_runs == []


def test_active_worker_appends_after_reader_captures_journal_prefix(tmp_path, monkeypatch):
    """Compact the captured prefix without dropping or duplicating concurrent appends"""
    writer = _service(root=tmp_path)
    reader = _service(root=tmp_path)
    session = writer.create()
    session.add_user_message(content="work")
    writer.save(session=session)
    recorder = _record(service=writer, session=session)
    recorder.emit(event=_usage())
    call = _call(path="pending")
    recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_started", call=call))
    writer.get_statistics()
    captured = Event()
    resume = Event()
    original = reader.repository.session_factory

    def pause_after_read(**kwargs):
        """Pause aggregate creation after the reader has captured history and journal"""
        captured.set()
        assert resume.wait(timeout=5)
        return original(**kwargs)

    monkeypatch.setattr(target=reader.repository, name="session_factory", value=pause_after_read)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(reader.load, session_id=session.id)

        try:
            assert captured.wait(timeout=5)
            result = ToolResult(name="read", status="ok", output="completed while loading")
            recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_finished", call=call, result=result))
            session.add_assistant_message(content="dialogue appended during load", usage={"input": 25, "output": 3})
            recorder.emit(event=_usage(iteration=1))
            writer.get_statistics()
        finally:
            resume.set()

        first = reading.result(timeout=5)

    assert _totals(session=first) == (240, 60, 120)
    assert first.subagent_activity[0]["calls"][0]["result"] is None
    directory = writer.location(session=session)
    assert [event["kind"] for event in session_journal.read_events(directory=directory)] == ["subagent_tool_finished", "message", "subagent_usage"]
    assert "dialogue appended during load" in (directory / "session_notes.md").read_text(encoding="utf-8")
    second = reader.load(session_id=session.id)
    assert [message.to_dict() for message in second.messages] == [message.to_dict() for message in session.messages]
    assert _totals(session=second) == (480, 120, 240)
    assert _materialize(session=second) == _materialize(session=session)
    assert list(session_journal.read_events(directory=directory)) == []
    recorder.emit(event=_usage(iteration=2))
    writer.get_statistics()
    third = reader.load(session_id=session.id)
    assert _totals(session=third) == (720, 180, 360)
    assert _materialize(session=third) == _materialize(session=session)


def test_usage_and_export_match_full_snapshot_with_equal_completion_times(tmp_path, monkeypatch, bound_ui_settings):
    """Compare real replay with a full save and verify statistics before run completion"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    session.add_assistant_message(content="Delegating", model="gpt-5.6-sol", usage={"input": 100, "output": 50, "cache_read": 25})
    service.save(session=session)
    recorder = _record(service=service, session=session)
    projection = CliAgentProjection()
    projection.session = session
    activity = SubagentActivity()
    activity.bind_session(session=session)
    clock = iter((time(), time(), 10.0, 11.0, 20.0, 20.0, 21.0, 22.0, 22.0, 22.0))
    monkeypatch.setattr("necli.application.sessions.event_recorder.time", SimpleNamespace(time=lambda: next(clock)))
    sink = CompositeEventSink(sinks=(activity, recorder, projection))
    tasks = (SubagentTask(prompt="A", role="research"), SubagentTask(prompt="B", role="research"))
    sink.emit(event=SubagentRunStarted(run_id="one", tasks=tasks, model_labels=("gpt-5.6-sol", "kimi-k3"), controls=(SimpleNamespace(cancel_requested=False, in_tool_thread=False),) * 2))
    sink.emit(event=_usage())
    sink.emit(event=_usage())
    sink.emit(event=_usage(index=1, model=""))
    first, second, third = [_call(path=path) for path in ("first", "second", "third")]

    for index, call in ((0, first), (1, second)):
        sink.emit(event=SubagentProgressEvent(run_id="one", index=index, kind="tool_started", call=call))

    for index, call, output in ((1, second, "result second"), (0, first, "result first")):
        sink.emit(event=SubagentProgressEvent(run_id="one", index=index, kind="tool_finished", call=call, result=ToolResult(name="read", status="ok", output=output)))

    sink.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_started", call=third))
    sink.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_finished", call=third, result=ToolResult(name="read", status="ok", output="result third")))
    recorder.emit(event=SubagentProgressEvent(run_id="other", index=0, kind="tool_started", call=first))
    recorder.emit(event=SubagentProgressEvent(run_id="other", index=0, kind="tool_finished", call=first, result=ToolResult(name="read", status="error", output="result other")))
    assert _totals(session=session) == (480, 120, 240)
    assert [buffer.input_tokens for buffer in projection.subagents["one"][1]] == [240, 240]
    directory = service.location(session=session)
    history = directory / "history.json"
    open_path = Path.open

    def no_history(path, *args, **kwargs):
        """Assert that the summaries and all-time statistics do not read the conversation"""
        assert path != history
        return open_path(path, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(target=Path, name="open", value=no_history)
        row = service.list_sessions(fast=True)[0]
        all_time = service.get_statistics()

    assert len([event for event in session_journal.read_events(directory=directory) if event["kind"] == "subagent_usage"]) == 2
    assert row["cumulative_tokens"] == 750
    assert row["tokens"] == 150
    assert row["cost"] == pytest.approx(expected=session.total_cost)
    period = service.get_statistics(days=1)

    for stats in (all_time, period):
        assert (stats["total_input_tokens"], stats["total_output_tokens"], stats["total_cache_read_tokens"]) == (580, 170, 265)
        assert (stats["subagent_input_tokens"], stats["subagent_output_tokens"], stats["subagent_cache_read_tokens"]) == (480, 120, 240)
        assert set(stats["subagents_by_model"]) == {"gpt-5.6-sol", "kimi-k3"}
        assert all(tokens["input_tokens"] == 240 for tokens in stats["subagents_by_model"].values())

    restored = _service(root=tmp_path).load(session_id=session.id)
    expected = _materialize(session=session)
    markdown = build_export_markdown(session=session)
    assert _materialize(session=restored) == expected
    assert build_export_markdown(session=restored) == markdown
    assert [message.to_dict() for message in restored.messages] == [message.to_dict() for message in session.messages]
    assert [call["completion_order"] for worker in expected for call in worker["calls"]] == [1, 2, 0, 3]
    assert [line for line in markdown.splitlines() if line.startswith("result ")] == ["result second", "result first", "result third", "result other"]
    sink.emit(event=SubagentRunFinished(run_id="one", results=()))
    asyncio.run(service.save_subagent_run(session=session, run_id="one"))
    assert service.get_statistics() == all_time
    assert service.get_statistics(days=1) == period
    completed = service.load(session_id=session.id)
    assert build_export_markdown(session=completed) == build_export_markdown(session=session)
    assert [run["status"] for run in completed.task_runs] == ["finished"]
    assert len(completed.subagent_runs) == 1


def test_subagent_activity_does_not_lose_reconciled_dialogue_or_continuity_notes(tmp_path):
    """Keep reconciled active tokens durable without touching compressed message payloads"""
    service = _service(root=tmp_path)
    session = service.create()
    archived = session.add_user_message(content="before compression")
    CompressionService(session=session).compress_reset(compressed_text="summary")
    service.save(session=session)
    prompt = session.add_user_message(content="latest question")
    original = prompt.tokens
    session.add_assistant_message(content="checking it", model="gpt-5.6-sol", usage={"input": 150, "output": 25})
    assert prompt.tokens != original
    recorder = _record(service=service, session=session)
    directory = service.location(session=session)
    history = directory / "history.json"
    original = history.read_bytes()
    recorder.emit(event=SubagentProgressEvent(run_id="one", index=0, kind="tool_started", call=_call(path="target")))
    service.get_statistics()
    assert history.read_bytes() == original
    assert "checking it" in (directory / "session_notes.md").read_text(encoding="utf-8")
    restored = _service(root=tmp_path).load(session_id=session.id)
    assert [(message.id, message.tokens) for message in restored.messages] == [(archived.id, archived.tokens), (prompt.id, prompt.tokens), (session.messages[-1].id, 25)]
    assert restored.last_provider_input == 150
    assert restored.latest_compression.summary == "summary"


def test_period_usage_keeps_its_response_dates_after_compaction(tmp_path, monkeypatch):
    """Count recent responses without shifting older usage into the current period"""
    service = _service(root=tmp_path)
    session = service.create()
    message = session.add_user_message(content="work")
    now = time()
    old = now - timedelta(days=2).total_seconds()
    message.timestamp = old
    session.updated_at = old
    service.save(session=session)
    recorder = _record(service=service, session=session)
    clock = iter((old, now))
    monkeypatch.setattr("necli.application.sessions.event_recorder.time", SimpleNamespace(time=lambda: next(clock)))
    recorder.emit(event=_usage())
    recorder.emit(event=_usage(iteration=1))
    before = service.get_statistics(days=1)
    assert before["subagent_input_tokens"] == 240
    session.pending_subagent_runs["one"] = {"task": {"id": "one", "status": "finished"}}
    asyncio.run(service.save_subagent_run(session=session, run_id="one"))
    service.save(session=session)
    assert service.get_statistics(days=1) == before
    assert service.get_statistics()["subagent_input_tokens"] == 480


def test_usage_statistics_include_unfinished_workers_without_existing_summary(tmp_path):
    """Expose billed usage in all views of a session that has never saved a snapshot"""
    service = _service(root=tmp_path)
    session = service.create()
    session.add_user_message(content="work")
    session.add_assistant_message(content="checking", model="gpt-5.6-sol", usage={"input": 100, "output": 50, "cache_read": 25})
    recorder = _record(service=service, session=session)
    recorder.emit(event=_usage())
    directory = service.location(session=session)
    assert not (directory / "summary.json").exists()
    rows = service.list_sessions(fast=True)
    assert (rows[0]["tokens"], rows[0]["cumulative_tokens"]) == (150, 450)
    assert rows[0]["cost"] == pytest.approx(expected=session.total_cost)

    for days in (None, 1):
        stats = service.get_statistics(days=days)
        assert (stats["total_input_tokens"], stats["total_output_tokens"], stats["total_cache_read_tokens"]) == (340, 110, 145)
        assert (stats["subagent_input_tokens"], stats["subagent_output_tokens"], stats["subagent_cache_read_tokens"]) == (240, 60, 120)
