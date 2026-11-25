from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.working_view import WorkingRound

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


def test_working_round_renders_progress_and_waiting(monkeypatch):
    """Verify active progress and background waiting render as Rich output"""
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.working_view.get_shell", lambda: None)
    projection = CliAgentProjection(render_store=RenderStore())
    projection.context = SimpleNamespace(
        silent_console=True, interrupt_level=0, hard_interrupted=False
    )
    working = WorkingRound(projection=projection, model="model", index=1)

    working.update_stream(text="working response")
    output = StringIO()
    Console(file=output, width=100).print(working.render())
    assert "Working" in output.getvalue()

    working.mark_waiting()
    output = StringIO()
    Console(file=output, width=100).print(working.render())
    assert "Waiting" in output.getvalue()


def test_working_round_persists_finished_usage(monkeypatch):
    """Verify finished metadata is persisted to the render store and session"""
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.working_view.get_shell", lambda: None)
    stored_messages = []
    projection = CliAgentProjection(render_store=RenderStore())
    projection.context = SimpleNamespace(
        silent_console=True, interrupt_level=0, hard_interrupted=False
    )
    projection.session = SimpleNamespace(
        add_worked_message=lambda *, content: stored_messages.append(content)
    )
    working = WorkingRound(projection=projection, model="model", index=2)
    working.begin_call(name="shell")
    working.finish_call(name="shell")
    working.set_usage(
        {"input_tokens": 4, "output_tokens": 5, "cache_read_input_tokens": 2}, stream_index=2
    )
    working.set_usage(
        {"input_tokens": 4, "output_tokens": 5, "cache_read_input_tokens": 2}, stream_index=2
    )

    working.add_subagent_usage(input_tokens=20, output_tokens=30, cache_read_tokens=10)
    working.subagent_ai_requests = 2
    working.subagent_calls = 3
    working.finish()

    item = projection.render_store.items[-1]
    assert item.kind == "working"
    assert item.payload["ai_requests"] == 1
    assert item.payload["input_tokens"] == 4
    assert item.payload["output_tokens"] == 5
    assert item.payload["cache_read_tokens"] == 2
    assert item.payload["subagent_input_tokens"] == 20
    assert item.payload["subagent_output_tokens"] == 30
    assert item.payload["subagent_cache_read_tokens"] == 10
    assert item.payload["tokens"] == 59
    assert json.loads(stored_messages[0])["subagent_input_tokens"] == 20
    assert item.payload["calls"] == 1
    assert json.loads(stored_messages[0])["outcome"] == "worked"
    saved = json.loads(stored_messages[0])
    assert saved["subagent_ai_requests"] == 2
    assert saved["subagent_calls"] == 3
