from types import SimpleNamespace

import pytest
from rich.text import Text

from necli.core.models.archive import ArchivedMapping, ArchiveReference
from necli.interfaces.cli.ui.agent import replay as history
from necli.interfaces.cli.ui.agent.render_store import RenderStore


@pytest.mark.parametrize(argnames="asynchronous", argvalues=[False, True])
@pytest.mark.parametrize(
    argnames=("budget", "visible_labels"),
    argvalues=[(20, ["раньше", "сейчас"]), (19, ["сейчас"]), (1, ["сейчас"])],
)
async def test_replay_budget_counts_rendered_characters_and_newlines(
    monkeypatch, bound_ui_settings, asynchronous, budget, visible_labels,
):
    """Count Unicode text and line breaks but not color or hyperlink sequences"""
    monkeypatch.setattr(history, "_term_width", lambda: 120)
    output = []
    monkeypatch.setattr(
        history, "get_shell", lambda: SimpleNamespace(
            bridge=SimpleNamespace(color_system="truecolor"),
            print_static_raw=lambda *, text: output.append(text),
        ),
    )
    store = RenderStore()
    store.add(kind="worked", payload={"label": "[bold link=https://example.test/older]раньше[/]"})
    store.add(kind="worked", payload={"label": "[bold link=https://example.test/newest]сейчас[/]"})
    store.add(kind="raw_console", payload={"output": "Do not replay this output"})

    if asynchronous:
        await history.replay_async(store=store, max_chars=budget, batch_size=1)
    else:
        history.replay(store=store, max_chars=budget)

    ansi = "".join(output)
    assert "\x1b]8;" in ansi
    lines = [line for line in Text.from_ansi(text=ansi).plain.splitlines() if line]

    if len(visible_labels) == 1:
        assert lines[0] == "Hidden older output blocks: 1. Full history is preserved, model context is unchanged"
        lines = lines[1:]

    assert [line.split()[-1] for line in lines] == visible_labels


def test_replay_reads_only_recent_archived_payloads_and_boundary(monkeypatch, bound_ui_settings):
    """Stop loading at the first excluded block and preserve lazy source items"""
    monkeypatch.setattr(history, "_term_width", lambda: 120)
    reads = []
    output = []
    store = RenderStore()
    store.add(kind="worked", payload={"label": "OLD_PREFIX"})
    store.add(kind="worked", payload={"label": "BOUNDARY_LABEL " * 100})
    store.add(kind="worked", payload={"label": "NEWEST_LABEL"})
    store.add(kind="raw_console", payload={"output": "SLASH_OUTPUT"})
    payloads = {str(index): item.payload for index, item in enumerate(store.items)}

    def read(*, session_id, key):
        """Record which blocks the replay actually reads from storage"""
        reads.append((session_id, key))
        return payloads[key]

    for index, item in enumerate(store.items):
        item.payload = ArchivedMapping(
            metadata={}, reference=ArchiveReference(session_id="session", key=str(index), read=read),
        )

    original = list(store.items)
    monkeypatch.setattr(
        history, "get_shell", lambda: SimpleNamespace(
            bridge=SimpleNamespace(color_system="truecolor"),
            print_static_raw=lambda *, text: output.append(text),
        ),
    )
    history.replay(store=store, max_chars=100)

    assert reads == [("session", "2"), ("session", "1")]
    terminal = Text.from_ansi(text="".join(output)).plain
    assert "Hidden older output blocks: 2. Full history is preserved, model context is unchanged" in terminal
    assert terminal.count("NEWEST_LABEL") == 1
    assert "BOUNDARY_LABEL" not in terminal
    assert "OLD_PREFIX" not in terminal
    assert "SLASH_OUTPUT" not in terminal
    assert store.items == original
    assert all(isinstance(item.payload, ArchivedMapping) for item in store.items)
