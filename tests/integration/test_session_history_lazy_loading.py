import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from necli.application.conversation import ApiSession
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.compression import CompressionService
from necli.bootstrap.session import create_session_service
from necli.infrastructure.persistence.session_payloads import SessionPayloads
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.cli.commands import history_display, slash_handler
from necli.interfaces.cli.ui.agent import replay
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class CharacterCounter:
    """Provide deterministic accounting without external tokenizer resources"""

    def count(self, *, text, model=""):
        """Count characters in model input"""
        return len(text)


@pytest.fixture
def sessions(tmp_path):
    """Compose the real filesystem-backed persistence boundary"""
    return create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=CharacterCounter(),
    )


def test_history_size_uses_only_file_metadata(sessions, monkeypatch):
    """Estimate large compressed sessions and partial identifiers without reading files"""
    session = sessions.create()
    session.add_user_message(content="archived" * 200_000)
    CompressionService(session=session).compress_reset(compressed_text="summary")
    sessions.save(session=session)
    directory = sessions.location(session=session)
    expected = (directory / "history.json").stat().st_size + (directory / "journal.jsonl").stat().st_size
    expected += sum(path.stat().st_size for path in (directory / "payloads").iterdir())
    forbidden = Mock(side_effect=AssertionError("history contents read before selection"))
    monkeypatch.setattr(target=Path, name="read_text", value=forbidden)
    monkeypatch.setattr(target=SessionPayloads, name="read", value=forbidden)
    assert sessions.history_size(session_id=session.id) == expected
    assert sessions.history_size(session_id=session.id[:8]) == expected
    assert sessions.history_size(session_id="missing") == 0
    assert sessions.history_size(session_id="../invalid") == 0
    assert expected > 1_000_000
    forbidden.assert_not_called()


def test_clean_session_load_does_not_rewrite_archive(sessions, monkeypatch):
    """Restore a clean compressed session without saving or opening archived content"""
    session = sessions.create()
    session.add_user_message(content="archived question")
    CompressionService(session=session).compress_reset(compressed_text="summary")
    session.add_user_message(content="active question")
    sessions.save(session=session)
    directory = sessions.location(session=session)
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in directory.rglob(pattern="*") if path.is_file()}
    forbidden = Mock(side_effect=AssertionError("unexpected archive access"))
    monkeypatch.setattr(target=sessions.repository, name="save", value=forbidden)
    monkeypatch.setattr(target=SessionPayloads, name="read", value=forbidden)
    loaded = sessions.load(session_id=session.id)
    assert loaded.active_messages[0].content == "active question"
    assert loaded.latest_compression.summary == "summary"
    assert loaded.message_count == 2
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before} == before
    forbidden.assert_not_called()


@pytest.mark.parametrize("choice", ["tail", "none"])
def test_switch_selects_before_load_and_keeps_model_context(sessions, monkeypatch, bound_ui_settings, choice):
    """Exercise real persistence and frontend activation after the terminal choice"""
    saved = sessions.create()
    saved.add_user_message(content="old-prefix" + "x" * 1_000_000)
    CompressionService(session=saved).compress_reset(compressed_text="preserved summary")
    saved.add_user_message(content="active question")
    saved.add_assistant_message(content="recent answer")
    sessions.save(session=saved)
    archived_key = saved.messages[0].archive_reference.key
    old = sessions.create()
    api = ApiSession(provider_id="test", model_id="model", gateway=SimpleNamespace())
    run = SimpleNamespace(session=old, conversation=SimpleNamespace(session=api, reset=api.messages.clear))
    run.replace_session = lambda *, session: setattr(run, "session", session)
    events = []
    output = []
    frontend = FrontendSessionService(session_service=sessions)
    ui = UiDependencies(settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None)

    async def run_overlay(*, overlay):
        """Choose display scope before either loading or saving any session"""
        assert run.session is old
        assert events == []
        events.append("choice")
        overlay.future = asyncio.get_running_loop().create_future()

        if choice == "none":
            assert overlay.handle_key(key="down", event=None)
            assert overlay.handle_key(key="down", event=None)

        assert overlay.handle_key(key="enter", event=None)
        return await overlay.future

    async def detach(*, state):
        """Require display selection before detaching the previous conversation"""
        assert events == ["choice", "save"]

    shell = SimpleNamespace(ui=ui, run_overlay=run_overlay, set_mentor=lambda *, text: None)
    state = SimpleNamespace(
        shell=shell, session=old, agent_run=run, frontend_sessions=frontend,
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        projection=CliAgentProjection(), save_session=lambda: events.append("save"),
        mentor_pending_messages=[], mentor_session=None,
    )
    monkeypatch.setattr(target=slash_handler, name="_detach_previous_session_background", value=detach)
    monkeypatch.setattr(target=slash_handler, name="restore_session_plan", value=lambda *, state: None)
    monkeypatch.setattr(target=slash_handler, name="clear_terminal", value=lambda: None)
    monkeypatch.setattr(target=replay, name="_raw", value=lambda *, text: output.append(text))
    reads = Mock()
    original_read = SessionPayloads.read

    def read_payload(self, *, session_id, key):
        """Record archive reads after the user has selected replay scope"""
        assert events == ["choice", "save"]
        reads(session_id=session_id, key=key)
        return original_read(self, session_id=session_id, key=key)

    monkeypatch.setattr(target=SessionPayloads, name="read", value=read_payload)
    asyncio.run(main=slash_handler._handle_switch_session(
        act=SimpleNamespace(switch_session=saved.id), state=state,
    ))
    assert events == ["choice", "save"]
    assert state.session.message_count == 2
    assert run.session is state.session
    assert [message.content for message in api.messages][-2:] == ["active question", "recent answer"]
    assert "preserved summary" in api.messages[0].content
    assert "old-prefix" not in "".join(output)

    if choice == "none":
        reads.assert_not_called()
        assert output == []
        assert state.projection.render_store.items == []
    else:
        assert reads.call_args_list == [
            call(session_id=saved.id, key=archived_key),
            *[call(session_id=saved.id, key=item.payload.reference.key) for item in state.projection.render_store.items],
        ]
        assert "recent answer" in "".join(output)
        assert state.projection.render_store.items[0].payload.materialize() == {"count": 1}


def test_standalone_history_choice_uses_metadata_only(sessions, monkeypatch):
    """Offer startup choices without restoring messages or computing the tail"""
    saved = sessions.create()
    saved.add_user_message(content="x" * 1_000_001)
    forbidden = Mock(side_effect=AssertionError("session loaded before startup choice"))
    monkeypatch.setattr(target=sessions, name="load", value=forbidden)
    selection = Mock(return_value=2)
    monkeypatch.setattr(target=history_display, name="select_direct", value=selection)
    assert asyncio.run(main=history_display.choose_history_start(sessions=sessions, session_id=saved.id)) is None
    selection.assert_called_once()
    forbidden.assert_not_called()
