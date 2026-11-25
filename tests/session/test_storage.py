from __future__ import annotations

import json
import time
from functools import partial
from pathlib import Path

import pytest

from necli.application.sessions.compression import CompressionService
from necli.application.sessions.session import Session as SessionAggregate
from necli.core.models.session import ArchivedMessage
from necli.core.models.tools import ToolCall
from necli.bootstrap.session import create_session_service
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.files.read import read

storage = None

Session = partial(
    SessionAggregate, pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter()
)


@pytest.fixture(autouse=True)
def redirect_sessions_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(
        __import__(name=__name__, fromlist=["storage"]),
        "storage",
        create_session_service(
            root=sessions_dir, pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter()
        ),
        raising=False,
    )
    yield sessions_dir


def _make_session(session_id: str, working_dir: str = "/tmp") -> Session:
    session = Session(session_id=session_id, working_dir=working_dir)
    session.add_user_message(content="User question", model="")
    session.add_assistant_message(
        content="Assistant answer",
        model="gpt-5.6-sol",
        duration=2.0,
        usage={"input": 100, "output": 50},
    )
    return session


def test_save_writes_history_and_summary(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_save")

    storage.save(session=session)

    assert (storage.location(session=session) / "history.json").exists()
    assert (storage.location(session=session) / "summary.json").exists()


def test_compressed_archive_search_and_read_preserve_full_payloads(redirect_sessions_dir: Path):
    """Search rebuilds its derived index and file reads resolve canonical archive references"""
    session = _make_session(session_id="archived_search")
    session.messages[0].content = "unique archive needle"
    original = [message.to_dict() for message in session.messages]
    CompressionService(session=session).compress_reset(compressed_text="summary")
    storage.save(session=session)
    repository = storage.repository
    first = repository.search(query="archive needle", exclude_session_id="other", date_from=None, date_to=None, limit=20, offset=0)
    assert [match.message_id for match in first.matches] == [session.messages[0].id]
    history_path = storage.location(session=session) / "history.json"
    result = read(call=ToolCall(tool_name="read", command="read", args={"path": str(object=history_path), "offset": 1, "limit": 1000}))
    assert result.status == "ok"
    restored = json.loads(s=result.output.split("\n", 1)[1])
    assert restored["messages"] == original
    assert "archive_payload" not in restored["messages"][0]


def test_partial_archive_edits_do_not_share_active_tail_or_cross_session_payloads(redirect_sessions_dir: Path):
    """Keep accounting and mutable active messages independent across two archived sessions"""
    first = _make_session(session_id="first_archive")
    second = _make_session(session_id="second_archive")
    second.messages[0].content = "second question"
    first.add_user_message(content="active first")
    second.add_user_message(content="active second")
    CompressionService(session=first).compress_reset_partial(compressed_text="first summary", tail_index=2)
    CompressionService(session=second).compress_reset_partial(compressed_text="second summary", tail_index=2)
    storage.save(session=first)
    storage.save(session=second)
    assert isinstance(first.messages[0], ArchivedMessage)
    assert isinstance(second.messages[0], ArchivedMessage)
    assert first.messages[0].archive_reference.session_id != second.messages[0].archive_reference.session_id
    first.active_messages[0].content = "updated first"
    storage.save(session=first)
    assert storage.load(session_id=first.id).active_messages[0].content == "updated first"
    assert storage.load(session_id=second.id).active_messages[0].content == "active second"
    assert storage.load(session_id=second.id).messages[0].content == "second question"


def test_save_writes_session_notes(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_notes")

    storage.save(session=session)

    assert (storage.location(session=session) / "session_notes.md").exists()


def test_load_restores_messages_and_accounting(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_load")
    storage.save(session=session)

    loaded = storage.load(session_id="persist_probe_load")

    assert loaded is not None
    assert loaded.id == "persist_probe_load"
    assert [message.role for message in loaded.messages] == ["user", "assistant"]
    assert loaded.models_used == ["gpt-5.6-sol"]
    assert loaded.last_model == "gpt-5.6-sol"
    assert loaded.input_tokens == 100
    assert loaded.output_tokens == 50
    assert loaded.message_count == 1
    assert loaded.title == "User question"
    assert loaded.working_dir == "/tmp"


def test_load_resolves_exact_id(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_exact")
    storage.save(session=session)

    loaded = storage.load(session_id="persist_probe_exact")

    assert loaded is not None
    assert loaded.id == "persist_probe_exact"


def test_load_resolves_unique_partial_id(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_partial_abc")
    storage.save(session=session)

    loaded = storage.load(session_id="persist_probe_partial")

    assert loaded is not None
    assert loaded.id == "persist_probe_partial_abc"


def test_load_ambiguous_partial_returns_none(redirect_sessions_dir: Path) -> None:
    storage.save(session=_make_session("ambiguity_probe_one"))
    storage.save(session=_make_session("ambiguity_probe_two"))

    assert storage.load(session_id="ambiguity_probe") is None


def test_load_missing_returns_none(redirect_sessions_dir: Path) -> None:
    assert storage.load(session_id="no_such_session_probe") is None


def test_load_empty_or_traversal_returns_none(redirect_sessions_dir: Path) -> None:
    assert storage.load(session_id="") is None
    assert storage.load(session_id="   ") is None
    assert storage.load(session_id="../../etc") is None


def test_save_removes_empty_session_dir(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_empty")
    storage.save(session=session)
    session.messages = []
    session._cost_cache = None

    storage.save(session=session)

    assert not storage.location(session=session).exists()


def test_load_corrupt_history_returns_none(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "corrupt_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text("{not json", encoding="utf-8")

    assert storage.load(session_id="corrupt_probe") is None


def test_load_invalid_message_returns_none(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "bad_message_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text(
        json.dumps({"messages": [{"role": "user", "content": 42}]}),
        encoding="utf-8",
    )

    assert storage.load(session_id="bad_message_probe") is None


def test_load_invalid_compression_preserves_history(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "bad_compression_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text(
        json.dumps(
            {
                "messages": [
                    {"id": "m1", "role": "user", "content": "One"},
                    {"id": "m2", "role": "assistant", "content": "Two"},
                ],
                "compressions": [
                    {
                        "id": "c1",
                        "timestamp": 1_600_000_000.0,
                        "model": "m",
                        "summary": "S",
                        "type": "full",
                        "through_message_id": "missing",
                        "round_count": 1,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = storage.load(session_id="bad_compression_probe")

    assert loaded is not None
    assert loaded.compression_error is not None
    assert loaded.compressions == []
    assert len(loaded.messages) == 2


def test_legacy_record_without_tokens_derives_them(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "legacy_tokens_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text(
        json.dumps(
            {
                "messages": [
                    {"id": "m1", "role": "user", "content": "Hello world message"},
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = storage.load(session_id="legacy_tokens_probe")

    assert loaded is not None
    assert loaded.messages[0].tokens > 0


def test_legacy_compressed_stats_restore_totals(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "legacy_stats_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text(
        json.dumps(
            {
                "messages": [
                    {"id": "m1", "role": "user", "content": "Question", "tokens": 8},
                    {
                        "id": "m2",
                        "role": "assistant",
                        "content": "Answer",
                        "tokens": 9,
                        "model": "old-model",
                    },
                ],
                "compressed_stats": {
                    "messages": 5,
                    "input_tokens": 400,
                    "output_tokens": 200,
                    "cache_read_tokens": 50,
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = storage.load(session_id="legacy_stats_probe")

    assert loaded is not None
    assert loaded.message_count == 6
    assert loaded.input_tokens == 408
    assert loaded.output_tokens == 209
    assert loaded.cache_read_tokens == 50


def test_legacy_subagent_usage_restores(redirect_sessions_dir: Path) -> None:
    session_dir = redirect_sessions_dir / "legacy_subagent_probe"
    session_dir.mkdir()
    (session_dir / "history.json").write_text(
        json.dumps(
            {
                "messages": [],
                "subagent_input_tokens": 100,
                "subagent_output_tokens": 60,
                "subagent_usage": {
                    "old-model": {"input_tokens": 100, "output_tokens": 60, "cache_read_tokens": 10}
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = storage.load(session_id="legacy_subagent_probe")

    assert loaded is not None
    assert loaded.subagent_usage == {
        "old-model": {"input_tokens": 100, "output_tokens": 60, "cache_read_tokens": 10}
    }


def test_save_preserves_provider_context_across_resume(redirect_sessions_dir: Path) -> None:
    session = _make_session("persist_probe_context")
    session.last_provider_input = 900
    storage.save(session=session)

    loaded = storage.load(session_id="persist_probe_context")

    assert loaded is not None
    assert loaded.last_provider_input == 900


def test_list_sessions_orders_newest_first(redirect_sessions_dir: Path) -> None:
    storage.save(session=_make_session("list_probe_old"))
    time.sleep(0.05)
    storage.save(session=_make_session("list_probe_new"))

    rows = storage.list_sessions(limit=10)

    assert [row["id"] for row in rows] == ["list_probe_new", "list_probe_old"]


def test_list_sessions_excludes_empty(redirect_sessions_dir: Path) -> None:
    session = _make_session("list_probe_full")
    storage.save(session=session)
    empty = Session(session_id="list_probe_empty", working_dir="/tmp")
    storage.save(session=empty)

    rows = storage.list_sessions(limit=10)

    assert [row["id"] for row in rows] == ["list_probe_full"]


def test_list_sessions_enriches_cost(redirect_sessions_dir: Path) -> None:
    storage.save(session=_make_session("list_probe_cost"))

    rows = storage.list_sessions(limit=10, fast=False)

    assert rows[0]["models"] == ["gpt-5.6-sol"]
    assert "cost" in rows[0]
    assert rows[0]["tokens"] > 0


def test_get_statistics_aggregates_totals(redirect_sessions_dir: Path) -> None:
    storage.save(session=_make_session("stats_probe_total"))

    stats = storage.get_statistics()

    assert stats["total_sessions"] == 1
    assert stats["total_messages"] == 1
    assert stats["total_input_tokens"] == 100
    assert stats["total_output_tokens"] == 50


def test_get_statistics_by_model(redirect_sessions_dir: Path) -> None:
    storage.save(session=_make_session("stats_probe_model"))

    stats = storage.get_statistics()

    model_stats = stats["by_model"]["gpt-5.6-sol"]
    assert model_stats["sessions"] == 1
    assert model_stats["input_tokens"] == 100
    assert model_stats["output_tokens"] == 50


@pytest.mark.parametrize("days", [None, 1, 7, 30])
def test_statistics_separate_subagents_after_persistence(redirect_sessions_dir: Path, days: int | None) -> None:
    """Preserve separate subagent usage across all-time and period queries"""
    session = _make_session(session_id="stats_separate")
    session.add_subagent_usage(input_tokens=200, output_tokens=70, cache_read_tokens=20, model="gpt-5.6-sol")
    session.add_subagent_run(run={
        "created_at": time.time(),
        "buffers": [{"model_label": "gpt-5.6-sol", "input_tokens": 200, "output_tokens": 70, "cache_read_tokens": 20}],
    })
    storage.save(session=session)
    stats = storage.get_statistics(days=days)
    assert stats["total_input_tokens"] == 300
    assert stats["total_output_tokens"] == 120
    assert stats["subagent_input_tokens"] == 200
    assert stats["subagent_output_tokens"] == 70
    assert stats["subagent_cache_read_tokens"] == 20
    assert stats["total_cache_read_tokens"] == 20
    assert stats["by_model"]["gpt-5.6-sol"]["cache_read_tokens"] == 20
    assert stats["subagent_cost"] == pytest.approx(expected=session.subagent_cost)
    assert stats["total_cost"] == pytest.approx(expected=session.total_cost)
    assert stats["subagents_by_model"]["gpt-5.6-sol"]["input_tokens"] == 200
    assert stats["by_model"]["gpt-5.6-sol"]["input_tokens"] == 300


@pytest.mark.parametrize("days", [1, 7, 30])
def test_get_statistics_period(redirect_sessions_dir: Path, days: int) -> None:
    """Count persisted measured usage for each supported recent period"""
    storage.save(session=_make_session("stats_probe_period"))

    stats = storage.get_statistics(days=days)

    assert stats["days"] == days
    assert stats["total_sessions"] == 1
    assert stats["total_input_tokens"] == 100


@pytest.mark.parametrize("days", [1, 7, 30])
@pytest.mark.parametrize("expired", [False, True])
def test_get_statistics_period_without_provider_usage(
    redirect_sessions_dir: Path, days: int, expired: bool,
) -> None:
    """Estimate missing provider usage and exclude activity outside the period"""
    session = _make_session(session_id="stats_without_usage")
    session.messages[-1].usage = None

    if expired:
        for message in session.messages:
            message.timestamp = time.time() - (days + 1) * 86400

    storage.save(session=session)
    stats = storage.get_statistics(days=days)

    if expired:
        assert stats["total_sessions"] == 0
        assert stats["total_input_tokens"] == 0
        assert stats["by_model"] == {}
    else:
        assert stats["total_sessions"] == 1
        assert stats["total_messages"] == 1
        assert stats["total_input_tokens"] == session.messages[0].tokens
        assert stats["total_output_tokens"] == session.messages[-1].tokens
        assert stats["total_cache_read_tokens"] == 0
        assert stats["by_model"]["gpt-5.6-sol"]["cache_read_tokens"] == 0
