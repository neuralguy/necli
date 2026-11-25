import asyncio
from types import SimpleNamespace

import pytest
from rich.text import Text

from necli.bootstrap.session import create_session_service
from necli.core.models.session import Message
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.cli.ui.agent import replay as history
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


@pytest.mark.parametrize(
    ("messages", "budget", "expected"),
    [
        ([], 10, 0),
        ([Message(role="user", content="12345"), Message(role="assistant", content="67890")], 10, 0),
        ([Message(role="user", content="12345"), Message(role="assistant", content="67890")], 9, 1),
        ([Message(role="assistant", content="oversized")], 2, 0),
        ([Message(role="user", content="old"), Message(role="assistant", content="oversized")], 2, 1),
        ([Message(role="user", content="old"), Message(role="assistant", content="a", reasoning="123456789")], 10, 1),
        ([Message(role="system", content="ignored" * 20), Message(role="assistant", content="a")], 1, 0),
    ],
)
def test_tail_selection_uses_visible_text_budget(messages, budget, expected):
    """Select whole messages from visible text rather than billed usage"""
    assert history.session_history_tail_start(
        session=SimpleNamespace(messages=messages), max_chars=budget,
    ) == expected


@pytest.mark.parametrize("legacy", [False, True])
def test_tail_keeps_preceding_tool_call_without_old_user_round(legacy):
    """Retain arguments and invocation identity when the budget starts at a result"""
    call = Message(
        role="tool_call", content='[{"id":"c","name":"read","args":{"path":"note.txt"}}]',
    )
    result = Message(role="tool_result", content="$ read\nnote contents")

    if not legacy:
        call.tool_calls = [{"id": "c", "name": "read", "args": {"path": "note.txt"}}]
        result.tool_results = [{"name": "read", "output": "note contents", "source_call_id": "c"}]

    session = SimpleNamespace(messages=[Message(role="user", content="old" * 100), call, result], latest_compression=None)
    start = history.session_history_tail_start(session=session, max_chars=1)
    store = history.build_session_render_store(session=session, start_index=start)
    assert start == 1
    assert store.items[0].to_dict()["payload"] == {"count": 1}
    assert store.items[1].payload["call"]["args"] == {"path": "note.txt"}
    assert store.items[1].payload["result"]["output"] == "note contents"


def test_structured_result_does_not_count_duplicated_content():
    """Measure the replay payload instead of its archived textual duplicate"""
    session = SimpleNamespace(messages=[
        Message(role="user", content="u"),
        Message(role="background_result", content="duplicate" * 1000,
                tool_results=[{"name": "read", "output": "12345"}]),
    ])
    assert history.session_history_tail_start(session=session, max_chars=6) == 0


def test_tail_reconstruction_skips_invalid_old_payload():
    """Do not parse or reconstruct skipped history"""
    session = SimpleNamespace(messages=[
        Message(role="worked", content="invalid JSON"),
        Message(role="assistant", content="recent"),
    ], latest_compression=None)
    store = history.build_session_render_store(session=session, start_index=1)
    assert [(item.kind, item.payload) for item in store.items] == [
        ("history_omitted", {"count": 1}),
        ("assistant", {"text": "recent", "subtitle": "", "message_num": 0}),
    ]


class TextTokenCounter:
    """Provide deterministic accounting independent of external tokenizers"""

    def count(self, *, text, model=""):
        """Count text for the session accounting contract"""
        return len(text) + len(model)


def test_tail_replay_preserves_archive_and_notice_on_expansion(tmp_path, monkeypatch, bound_ui_settings):
    """Replay a saved tail twice without changing persisted or in-memory history"""
    sessions = create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=TextTokenCounter(),
    )
    session = sessions.create(working_dir=str(tmp_path))
    session.add_user_message(content="old question")
    session.add_assistant_message(content="recent answer", reasoning="recent reasoning")
    sessions.save(session=session)
    paths = list(tmp_path.rglob(pattern="history.json"))
    assert len(paths) == 1
    original = paths[0].read_bytes()
    messages = [message.to_dict() for message in session.messages]
    output = []
    monkeypatch.setattr(history, "_raw", lambda *, text: output.append(text))
    projection = CliAgentProjection()
    store = asyncio.run(history.print_session_history_async(
        session=session, store=projection.render_store, projection=projection, start_index=1,
    ))
    first = Text.from_ansi(text="".join(output)).plain
    output.clear()
    history.replay(store=store, expand=True)
    second = Text.from_ansi(text="".join(output)).plain
    assert "old question" not in first
    assert "recent answer" in first
    assert "recent reasoning" in first
    assert first == second
    assert store.items[0].kind == "history_omitted"
    assert paths[0].read_bytes() == original
    assert [message.to_dict() for message in session.messages] == messages
