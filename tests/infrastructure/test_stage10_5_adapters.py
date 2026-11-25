import json
import subprocess
from unittest.mock import Mock

import pytest

from necli.application.sessions.service import SessionService, restore_session, snapshot_session
from necli.application.sessions.session import Session, iter_assistant_usage
from necli.core.models.git import GitError
from necli.core.models.prompts import UserPrompt
from necli.infrastructure.configuration import permissions, pinned
from necli.infrastructure.configuration.frontend import (
    DisplaySettingsAdapter,
    PermissionSettingsAdapter,
    PinnedSessionsAdapter,
)
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
from necli.infrastructure.git import GitRepository
from necli.infrastructure.hooks import runtime
from necli.infrastructure.hooks.schema import HookOutcome
from necli.infrastructure.persistence import settings_store as settings
from necli.infrastructure.persistence.sessions import JsonSessionRepository, _history_context_tokens
from necli.infrastructure.persistence.user_prompts import FileUserPromptRepository
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.notes import FileSessionNotesRepository
from necli.infrastructure.subagents.progress import ProgressStoreFactory


class CountingTokens:
    """Supply deterministic counting without tokenizer resources"""

    def __init__(self):
        """Record calls to token counting"""
        self.calls = []

    def count(self, *, text: str, model: str = "") -> int:
        """Count characters and record the model"""
        self.calls.append((text, model))
        return len(text)


def test_session_repository_roundtrip(tmp_path):
    """Exercise snapshots, notes, migration and statistics through real storage"""
    counter = CountingTokens()
    repository = JsonSessionRepository(
        root=tmp_path,
        session_factory=Session,
        snapshot_factory=snapshot_session,
        aggregate_factory=restore_session,
        usage_iterator=iter_assistant_usage,
        token_counter=counter,
    )
    service = SessionService(
        repository=repository, pricing=ModelPricingCatalog(), token_counter=counter
    )
    session = service.create(working_dir=str(tmp_path))
    session.add_user_message(content="question", model="sample")
    session.add_assistant_message(content="answer", model="sample")
    snapshot = snapshot_session(session=session)
    assert "token_counter" not in snapshot.metadata
    assert "accounting" not in snapshot.metadata
    service.save(session=session)
    restored = service.load(session_id=session.id[:12])
    assert restored.token_counter is counter
    assert [message.content for message in restored.messages] == ["question", "answer"]
    assert "SESSION NOTES (continuity for long tasks)" in FileSessionNotesRepository().read(
        session_dir=repository.location(session_id=session.id)
    )
    assert service.list_sessions()[0]["messages"] == 1
    assert service.get_statistics(days=1)["total_sessions"] == 1
    path = repository.location(session_id=session.id) / "history.json"
    history = json.loads(s=path.read_text(encoding="utf-8"))
    history["messages"][0].pop("tokens")
    path.write_text(data=json.dumps(obj=history), encoding="utf-8")
    migrated = repository.load(session_id=session.id)
    assert migrated.messages[0].tokens == len("question")
    assert ("question", "sample") in counter.calls


def test_context_summary_uses_injected_counter():
    """Exercise compressed legacy context estimation with the configured counter"""
    counter = CountingTokens()
    data = {
        "messages": [
            {"id": "first", "role": "user", "tokens": 10},
            {"id": "second", "role": "assistant", "tokens": 7, "model": "sample"},
        ],
        "compressions": [
            {
                "id": "compression",
                "timestamp": 1,
                "type": "full",
                "through_message_id": "first",
                "summary": "summary",
                "round_count": 1,
            }
        ],
    }
    assert _history_context_tokens(data=data, token_counter=counter) == 14
    assert counter.calls == [("summary", "sample")]


def test_prompt_repository(tmp_path, monkeypatch):
    """Exercise canonical prompt records and migration only after initialization"""
    monkeypatch.setattr(target=settings, name="CONFIG_FILE", value=tmp_path / "settings.json")
    monkeypatch.setattr(target=settings, name="_config_cache", value=None)
    monkeypatch.setattr(target=settings, name="_config_load_failed", value=False)
    legacy = tmp_path / "legacy.md"
    legacy.write_text(data="legacy instructions", encoding="utf-8")
    repository = FileUserPromptRepository(
        directory=tmp_path / "prompts", legacy_path=legacy, settings=SettingsAdapter()
    )
    assert not repository.directory.exists()
    repository.initialize()
    assert not legacy.exists()
    assert repository.get_active_user_prompt().text == "legacy instructions"
    created = repository.create_user_prompt(name="custom", text=" custom instructions ")
    assert isinstance(created, UserPrompt)
    assert repository.get_active_user_prompt() == created
    assert len(repository.list_user_prompts()) == 2
    repository.select_user_prompt(name="default")
    assert repository.get_active_user_prompt().name == "default"
    updated = repository.update_user_prompt(name="custom", text=" revised instructions ")
    assert updated == UserPrompt(
        name="custom", path=tmp_path / "prompts" / "custom.md", text="revised instructions"
    )
    assert repository.get_active_user_prompt().name == "default"
    assert (tmp_path / "prompts" / "custom.md").read_text(
        encoding="utf-8"
    ) == "revised instructions\n"

    with pytest.raises(expected_exception=FileNotFoundError):
        repository.update_user_prompt(name="missing", text="instructions")

    repository.delete_user_prompt(name="default")
    assert repository.get_active_user_prompt() is None

    with pytest.raises(expected_exception=ValueError):
        repository.create_user_prompt(name="../escape")


def test_file_state_and_progress(tmp_path):
    """Exercise explicit workspace capture and run identifier path resolution"""
    file = tmp_path / "file.txt"
    file.write_text(data="text", encoding="utf-8")
    states = WorkspaceFileStateReader().capture(
        working_dir=str(tmp_path), paths={"file.txt", "missing.txt"}
    )
    assert states["file.txt"][1] == 4
    assert states["missing.txt"] is None
    factory = ProgressStoreFactory(root=tmp_path / "runs")
    store = factory(run_id="run")
    assert not store.run_directory.exists()
    store.initialize(total=2)
    assert store.progress_path == tmp_path / "runs" / "run" / "progress.md"
    assert not store.shared_path.exists()
    assert (store.run_directory / "results").is_dir()

    with pytest.raises(expected_exception=ValueError):
        factory(run_id="../escape")


def test_frontend_settings(tmp_path, monkeypatch):
    """Exercise real permission scopes, pin toggling and display selections"""
    monkeypatch.setattr(target=settings, name="CONFIG_FILE", value=tmp_path / "settings.json")
    monkeypatch.setattr(target=settings, name="_config_cache", value=None)
    monkeypatch.setattr(target=settings, name="_config_load_failed", value=False)
    monkeypatch.setattr(target=permissions, name="_SESSION", value={})
    monkeypatch.setattr(target=permissions, name="_PROCESS", value={})
    monkeypatch.setattr(target=pinned, name="_PATH", value=tmp_path / "pinned.json")
    permission = PermissionSettingsAdapter()
    permission.set_decision(tool="read", decision="allow", scope="forever")
    assert permission.get_decision(tool="read") == "allow"
    assert permission.get_scope(tool="read") == "forever"
    permission.set_decision(tool="read", decision="deny", scope="session")
    permission.reset_session()
    assert permission.get_scope(tool="read") == "forever"
    permission.reset_tool(tool="read")
    assert permission.get_decision(tool="read") == "ask"
    permission.reset_all()
    pins = PinnedSessionsAdapter()
    assert pins.toggle(sid="session")
    assert pins.get_pinned() == {"session"}
    assert not pins.toggle(sid="session")
    display = DisplaySettingsAdapter(settings=settings)
    display.set_full_blocks(compact=True, blocks={"read"})
    assert display.get_full_blocks(compact=True) == {"read"}
    assert display.is_block_full(block_name="read", compact=True)


def test_runtime_hooks(monkeypatch, tmp_path):
    """Exercise the configured hook outcome mapping with exact keyword forwarding"""
    execute = Mock(return_value=HookOutcome())
    monkeypatch.setattr(target=runtime, name="run_hooks", value=execute)
    result = runtime.RuntimeHooks().run(
        event="BeforeTool", payload={"tool": "read"}, working_directory=tmp_path
    )
    execute.assert_called_once_with(
        event="BeforeTool", payload={"tool": "read"}, working_dir=str(tmp_path)
    )
    assert result["blocked"] is False
    assert result["system_messages"] == []


def test_git_repository_failure(monkeypatch):
    """Check repository process failures produce canonical errors without translation"""
    failure = OSError("process unavailable")
    monkeypatch.setattr(target=subprocess, name="run", value=Mock(side_effect=failure))

    with pytest.raises(expected_exception=GitError) as caught:
        GitRepository().load_snapshot(workdir="/unused")

    assert caught.value.__cause__ is failure
    assert "process unavailable" in str(caught.value)

    with pytest.raises(expected_exception=GitError, match="No files selected"):
        GitRepository().stash_files(workdir="/unused", files=[])


