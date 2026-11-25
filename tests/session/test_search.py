import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.bootstrap.session import create_session_service
from necli.core.models.session import CompressionBoundary, Message
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter


@pytest.fixture
def sessions(tmp_path):
    """Build a real archive repository under an isolated data root"""
    return create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(),
        token_counter=LocalTokenCounter(),
    )


def save_archive(*, sessions, session_id, working_dir, messages):
    """Persist a conversation with deterministic message timestamps"""
    session = sessions.create(working_dir=working_dir)
    session.id = session_id
    session.messages = [
        Message(
            role=role, content=content, timestamp=datetime.fromisoformat(stamp).timestamp(),
            id=f"{session_id}-{index}",
        )
        for index, (role, content, stamp) in enumerate(messages)
    ]
    sessions.save(session=session)
    return session


def search(*, sessions, **overrides):
    """Run a repository search with explicit defaults"""
    arguments = dict(
        query="поиск", exclude_session_id="current", date_from=None,
        date_to=None, limit=20, offset=0,
    )
    arguments.update(overrides)
    return sessions.repository.search(**arguments)


def test_archives_dates_pagination_and_no_writes(sessions, monkeypatch):
    """Search all projects by local message date without loading or rewriting archives"""
    first = save_archive(
        sessions=sessions, session_id="first", working_dir="/project-one",
        messages=[
            ("user", "ПОИСК старого решения", "2026-10-01T00:00:00"),
            ("assistant", "Поиск завершён", "2026-10-02T23:59:59"),
            ("system", "поиск скрытого сообщения", "2026-10-02T23:59:59"),
            ("tool", "поиск вывода инструмента", "2026-10-02T23:59:59"),
            ("assistant", "поиск вне диапазона", "2026-10-03T00:00:00"),
        ],
    )
    first.compressions = [CompressionBoundary(
        summary="Archived work", through_message_id=first.messages[1].id,
        compression_type="full", round_count=1,
    )]
    sessions.save(session=first)
    save_archive(
        sessions=sessions, session_id="other", working_dir="/project-two",
        messages=[("user", "поиск другого проекта", "2026-10-02T12:00:00")],
    )
    save_archive(
        sessions=sessions, session_id="current", working_dir="/project-one",
        messages=[("user", "поиск текущей сессии", "2026-10-02T20:00:00")],
    )
    paths = list(sessions.repository.root.rglob("*"))
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths if path.is_file()}
    monkeypatch.setattr(
        target=sessions.repository, name="load", value=Mock(side_effect=AssertionError("No load")),
    )
    bounds = dict(date_from=date(year=2026, month=10, day=1), date_to=date(year=2026, month=10, day=2))
    page = search(sessions=sessions, limit=2, **bounds)
    last = search(sessions=sessions, limit=2, offset=2, **bounds)

    assert [match.message_id for match in page.matches] == ["first-1", "other-0"]
    assert page.has_more
    assert [match.message_id for match in last.matches] == ["first-0"]
    assert not last.has_more
    assert not page.warnings
    assert page.matches[1].working_dir == "/project-two"
    assert Path(page.matches[0].history_path).name == "history.json"
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before} == before
    assert set(sessions.repository.root.rglob("*")) == set(paths) | {sessions.repository.root / "search.sqlite3"}
    assert len(search(sessions=sessions, date_from=date(year=2026, month=10, day=3)).matches) == 1
    assert len(search(sessions=sessions, date_to=date(year=2026, month=10, day=1)).matches) == 1
    assert not search(sessions=sessions, offset=100).matches
    assert not search(sessions=sessions, query="absent").matches


def test_unicode_snippet_and_literal_search(sessions):
    """Keep excerpts aligned when Unicode case folding expands characters"""
    save_archive(
        sessions=sessions, session_id="unicode", working_dir="/project",
        messages=[("user", f"{'ß' * 900}ИСКОМЫЙ [текст]{'x' * 900}", "2026-10-02T12:00:00")],
    )
    result = search(sessions=sessions, query="искомый [ТЕКСТ]")

    assert len(result.matches) == 1
    assert "ИСКОМЫЙ [текст]" in result.matches[0].snippet
    assert len(result.matches[0].snippet) <= 602
    assert result.matches[0].snippet.startswith("…")
    assert result.matches[0].snippet.endswith("…")


@pytest.mark.parametrize("content", ["{broken", "[]", '{"messages":[null]}', '{"messages":{}}'])
def test_bad_archive_reports_warning(sessions, content):
    """Report unreadable archive content while returning matches from healthy sessions"""
    save_archive(
        sessions=sessions, session_id="healthy", working_dir="/project",
        messages=[("user", "поиск", "2026-10-02T12:00:00")],
    )
    broken = sessions.repository.root / "broken"
    broken.mkdir()
    (broken / "history.json").write_text(data=content, encoding="utf-8")
    result = search(sessions=sessions)

    assert len(result.matches) == 1
    assert len(result.warnings) == 1
    assert "broken/history.json" in result.warnings[0]


def test_missing_and_unavailable_root(sessions, monkeypatch):
    """Distinguish an absent history root from a filesystem access failure"""
    assert not search(sessions=sessions).matches

    monkeypatch.setattr(target=Path, name="iterdir", value=Mock(side_effect=PermissionError("denied")))

    with pytest.raises(expected_exception=PermissionError, match="denied"):
        search(sessions=sessions)


def test_missing_history_is_reported(sessions):
    """Surface missing history files rather than silently losing a saved session"""
    (sessions.repository.root / "missing").mkdir(parents=True)
    result = search(sessions=sessions)

    assert not result.matches
    assert "FileNotFoundError" in result.warnings[0]


def test_index_reuse_refresh_removal_and_repair(sessions, monkeypatch):
    """Reuse persisted entries while refreshing changed, removed and repaired histories"""
    session = save_archive(
        sessions=sessions, session_id="indexed", working_dir="/project",
        messages=[("user", "поиск", "2026-10-02T12:00:00")],
    )
    assert len(search(sessions=sessions).matches) == 1
    reopened = create_session_service(
        root=sessions.repository.root, pricing=ModelPricingCatalog(),
        token_counter=LocalTokenCounter(),
    )

    with monkeypatch.context() as patch:
        patch.setattr(target=Path, name="read_text", value=Mock(side_effect=AssertionError("No reread")))
        assert len(search(sessions=reopened).matches) == 1

    session.messages[0].content = "обновлённый запрос"
    sessions.save(session=session)
    assert not search(sessions=sessions).matches
    assert len(search(sessions=sessions, query="обновлённый").matches) == 1
    history_path = sessions.repository.location(session_id=session.id) / "history.json"
    history_path.write_text(data="{broken", encoding="utf-8")
    corrupted = search(sessions=sessions, query="обновлённый")
    assert not corrupted.matches
    assert corrupted.warnings

    with monkeypatch.context() as patch:
        patch.setattr(target=Path, name="read_text", value=Mock(side_effect=AssertionError("No reread")))
        assert search(sessions=sessions).warnings == corrupted.warnings

    sessions.save(session=session)
    repaired = search(sessions=sessions, query="обновлённый")
    assert len(repaired.matches) == 1
    assert not repaired.warnings
    history_path.unlink()
    removed = search(sessions=sessions, query="обновлённый")
    assert not removed.matches
    assert removed.warnings


def test_concurrent_index_refresh(sessions):
    """Serialize simultaneous initial indexing without duplicating search results"""
    save_archive(
        sessions=sessions, session_id="parallel", working_dir="/project",
        messages=[("user", "поиск", "2026-10-02T12:00:00")],
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(search, sessions=sessions) for _ in range(2)]
        results = [future.result() for future in futures]

    assert all(len(result.matches) == 1 and not result.warnings for result in results)


def test_removed_archive_directory(sessions):
    """Purge a removed session from the index without deleting the index database"""
    session = save_archive(
        sessions=sessions, session_id="removed", working_dir="/project",
        messages=[("user", "поиск", "2026-10-02T12:00:00")],
    )
    assert search(sessions=sessions).matches
    directory = sessions.repository.location(session_id=session.id)

    for path in directory.iterdir():
        path.unlink()

    directory.rmdir()
    assert not search(sessions=sessions).matches
    assert (sessions.repository.root / "search.sqlite3").is_file()


def test_archive_without_summary(sessions):
    """Search a canonical history independently of derived summary files"""
    directory = sessions.repository.root / "history-only"
    directory.mkdir(parents=True)
    (directory / "history.json").write_text(
        data=json.dumps(obj={"messages": [Message(role="user", content="поиск").to_dict()]}),
        encoding="utf-8",
    )

    assert len(search(sessions=sessions).matches) == 1
