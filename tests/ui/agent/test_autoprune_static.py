from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.core.models.agent_events import AgentNotice
from necli.core.models.events import ContextPruned
from necli.interfaces.cli.ui.agent import presenter as presenter_module
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter


@pytest.mark.parametrize("feature", ["file_dedup", "tool_folding", "context_compaction"])
def test_autoprune_events_do_not_render_static_status(feature):
    """Keep pruning events available without printing static notices"""
    presenter = object.__new__(RichAgentPresenter)
    presenter.projection = SimpleNamespace(stream=Mock())
    presenter._render_status = Mock()
    events = [
        ContextPruned(feature=feature, blocks=1, saved_chars=100),
        AgentNotice(code=f"autoprune.applied_{feature}", parameters={"blocks": 1, "saved": 100}),
    ]

    for event in events:
        presenter.emit(event=event)

    assert presenter.projection.stream.emit.call_count == 2
    presenter._render_status.assert_not_called()


def test_other_notices_still_render(monkeypatch):
    """Preserve static output for unrelated application notices"""
    monkeypatch.setattr(
        target=presenter_module,
        name="tr",
        value=lambda **kwargs: kwargs["key"],
    )
    presenter = object.__new__(RichAgentPresenter)
    presenter._render_status = Mock()
    presenter._render_notice(event=AgentNotice(code="help.reflect", parameters={}))
    presenter._render_status.assert_called_once()
    assert presenter._render_status.call_args.kwargs["event"].message == "help.reflect"
