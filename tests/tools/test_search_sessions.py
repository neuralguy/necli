from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.bootstrap.session import create_session_service
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.search_sessions import TOOL


@pytest.fixture
def runtime(tmp_path):
    """Compose the real tool executor against saved JSON conversations"""
    sessions = create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(),
        token_counter=LocalTokenCounter(),
    )

    for session_id in ("old", "current"):
        session = sessions.create(working_dir=str(tmp_path))
        session.id = session_id
        session.messages = [Message(
            role="user", content="Решение проблемы", id=f"{session_id}-message",
            timestamp=datetime(year=2026, month=10, day=2, hour=23, minute=59, second=59).timestamp(),
        )]
        sessions.save(session=session)

    registry = ToolRegistry()
    registry.register(tool=TOOL)
    settings = Mock()
    settings.get.return_value = []
    hooks = Mock()
    hooks.run.return_value = {}
    factory = RegistryRunToolServicesFactory(
        registry=registry, settings=settings, hooks=hooks, diagnostics=Mock(),
        cancellation_factory=Mock, session_repository=sessions.repository,
    )
    context = SimpleNamespace(
        mode="planning", session_id="current", working_dir=str(tmp_path),
        event_handler=NullEventSink(), permission_policy=None, tool_cancel_scope=None,
    )
    return SimpleNamespace(
        sessions=sessions, registry=registry, settings=settings, factory=factory,
        context=context, directory=tmp_path,
    )


async def execute(*, runtime, arguments):
    """Invoke a search through composed schema validation and executor lifecycle"""
    services = runtime.factory(
        context=runtime.context, model=SimpleNamespace(provider_id="test", model_id="test"),
        interaction=None, background=False,
    )
    return await services.executor.execute(
        call=ToolCall(tool_name="search_sessions", command="search_sessions", args=arguments, id="search-call"),
        working_directory=runtime.directory,
    )


@pytest.mark.parametrize("mode", ["planning", "agent"])
async def test_search_excludes_current_session_and_matches_case_insensitively(runtime, mode):
    """Exercise the actual archive search in every supported main-agent mode"""
    runtime.context.mode = mode
    result = await execute(runtime=runtime, arguments={
        "query": "рЕШЕНИЕ", "date_from": "2026-10-02", "date_to": "2026-10-02",
    })

    assert result.status == "ok"
    assert result.source_call_id == "search-call"
    assert [match["session_id"] for match in result.data["results"]] == ["old"]
    assert "Решение проблемы" in result.output
    assert "history.json" in result.output
    assert not result.data["has_more"]
    assert result.effects[0].kind == "read"


async def test_swarm_rejects_archive_search_without_accessing_repository(runtime, monkeypatch):
    """Reject session search in swarm mode before dispatching the archive repository"""
    repository_search = Mock(side_effect=AssertionError("Archive lookup must not run"))
    monkeypatch.setattr(target=runtime.sessions.repository, name="search", value=repository_search)
    runtime.context.mode = "swarm"

    result = await execute(runtime=runtime, arguments={"query": "Решение"})

    assert result.status == "error"
    assert "not available in swarm mode" in result.output
    repository_search.assert_not_called()


@pytest.mark.parametrize("arguments", [
    {}, {"query": ""}, {"query": " "}, {"query": "\t\n"}, {"query": "\u00a0"},
    {"query": "x", "date_from": "2026-02-30"},
    {"query": "x", "date_to": "2026-13-01"}, {"query": "x", "date_from": "20261001"},
    {"query": "x", "date_from": 2026}, {"query": "x", "limit": 101},
    {"query": "x", "offset": -1}, {"query": "x", "offset": 100001},
    {"query": "x", "session_id": "old"}, {"query": "x", "scope": "project"},
])
async def test_executor_rejects_invalid_arguments(runtime, arguments, monkeypatch):
    """Reject invalid dates, removed filters and paging bounds before touching archives"""
    repository_search = Mock(side_effect=AssertionError("Search must not run"))
    monkeypatch.setattr(target=runtime.sessions.repository, name="search", value=repository_search)
    result = await execute(runtime=runtime, arguments=arguments)

    assert result.status == "error"
    assert "Invalid arguments" in result.output
    repository_search.assert_not_called()


async def test_reversed_date_range_is_rejected(runtime):
    """Explain a semantically invalid date interval"""
    result = await execute(runtime=runtime, arguments={
        "query": "x", "date_from": "2026-10-03", "date_to": "2026-10-02",
    })

    assert result.status == "error"
    assert result.output == "date_from must not be later than date_to"


async def test_disabled_tool_cannot_search(runtime):
    """Honor existing persisted tool disablement"""
    runtime.settings.get.return_value = ["search_sessions"]
    result = await execute(runtime=runtime, arguments={"query": "Решение"})

    assert result.status == "error"
    assert "disabled" in result.output


async def test_archive_permission_failure_returns_error(runtime, monkeypatch):
    """Return an actionable tool error for inaccessible archive storage"""
    monkeypatch.setattr(
        target=runtime.sessions.repository, name="search", value=Mock(side_effect=PermissionError("denied")),
    )
    result = await execute(runtime=runtime, arguments={"query": "Решение"})

    assert result.status == "error"
    assert "Session search failed: PermissionError: denied" in result.output


async def test_empty_search_and_continuation(runtime):
    """Expose both empty results and pagination instructions to the model"""
    empty = await execute(runtime=runtime, arguments={"query": "not present"})
    runtime.context.session_id = "new-session"
    first = await execute(runtime=runtime, arguments={"query": "Решение", "limit": 1})
    last = await execute(runtime=runtime, arguments={"query": "Решение", "limit": 1, "offset": 1})

    assert empty.status == "ok"
    assert empty.data["results"] == []
    assert not empty.data["has_more"]
    assert first.data["has_more"]
    assert "offset=1" in first.output
    assert not last.data["has_more"]
    assert first.data["results"][0]["session_id"] != last.data["results"][0]["session_id"]


def test_builtin_search_registration_and_policy():
    """Make search discoverable in the production builtin catalog without subagent exposure"""
    registry = create_builtin_tool_registry()

    assert registry.get(name="search_sessions") is TOOL
    assert TOOL.descriptor.policy.read_only
    assert not TOOL.descriptor.policy.allowed_roles
