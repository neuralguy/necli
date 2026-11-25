import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from necli.core.models.agent_events import RoundProgressEvent
from necli.interfaces.cli.ui.agent import replay, working_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.configuration.i18n import t as tr


@pytest.mark.parametrize("state", ["working", "waiting", "stopping", "worked", "stopped", "interrupted", "retry"])
@pytest.mark.parametrize("model", ["child-model", ""])
def test_current_model_in_all_statuses(monkeypatch, bound_ui_settings, state, model):
    """Render the latest routed model before the duration in each status"""
    monkeypatch.setattr(working_view, "get_shell", lambda: None)
    projection = CliAgentProjection()
    projection.context = SimpleNamespace(silent_console=True, interrupt_level=0, hard_interrupted=False)
    projection.emit(event=RoundProgressEvent(kind="start", model="router", index=1))
    projection.emit(event=RoundProgressEvent(kind="continue", model="router", index=2))
    projection.emit(event=RoundProgressEvent(kind="model", model=model))
    working = projection.working

    if not model:
        working.model = ""

    if state == "waiting":
        projection.emit(event=RoundProgressEvent(kind="waiting"))
    elif state == "stopping":
        projection.context.interrupt_level = 1
    elif state == "retry":
        working.set_retry_status(attempt=1, total=3)
    elif state in {"worked", "stopped", "interrupted"}:
        projection.emit(event=RoundProgressEvent(kind="finish", outcome=state))

    working.started_at = 10.0
    monkeypatch.setattr(working_view.time, "monotonic", lambda: 11.0)

    if not working.active:
        working.finished_at = 11.0

    header = working.render(final=not working.active).renderables[0].plain

    if state == "retry":
        label = tr(key="working.retrying", attempt=1, total=3)
    else:
        label = tr(key=f"status.{state}")

    if model:
        assert f"{label} ({model}) 1s" in header
        assert "router" not in header
    else:
        assert f"{label} 1s" in header
        assert "()" not in header


@pytest.mark.parametrize("outcome", ["worked", "stopped", "interrupted"])
def test_model_persists_and_replays(monkeypatch, bound_ui_settings, outcome):
    """Preserve the last selected model in stored metadata and replay output"""
    monkeypatch.setattr(working_view, "get_shell", lambda: None)
    projection = CliAgentProjection()
    projection.context = SimpleNamespace(silent_console=True, interrupt_level=0, hard_interrupted=False)
    projection.session = Mock()
    projection.emit(event=RoundProgressEvent(kind="start", model="router", index=1))
    projection.emit(event=RoundProgressEvent(kind="continue", model="router", index=2))
    projection.emit(event=RoundProgressEvent(kind="model", model="child-model"))
    projection.emit(event=RoundProgressEvent(kind="finish", outcome=outcome))
    stored = json.loads(s=projection.session.add_worked_message.call_args.kwargs["content"])
    assert stored["model"] == "child-model"
    item = projection.render_store.items[-1]
    assert item.payload["model"] == "child-model"
    output = StringIO()
    monkeypatch.setattr(replay, "_out", lambda: Console(file=output, width=120, color_system=None))
    replay._replay_item(item=item, show_tool_combined=Mock(), show_command=Mock(), render_md_panel=Mock())
    assert f"{tr(key=f'status.{outcome}')} (child-model)" in output.getvalue()
