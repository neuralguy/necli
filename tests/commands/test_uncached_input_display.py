from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.core.models.agent_events import ModelResponseReceived
from necli.core.models.session import Message
from necli.interfaces.cli.commands.export import _assistant_meta
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.working_view import WorkingRound
from necli.interfaces.headless.projection import HeadlessProjection


@pytest.mark.parametrize("cached, expected", [(1460000, "120.0K"), (1580000, "0"), (0, "1.58M")])
def test_live_working_input_excludes_cache(monkeypatch, cached, expected, bound_ui_settings):
    """Render new input tokens without changing recorded total usage"""
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.working_view.get_shell", lambda: None)
    projection = CliAgentProjection(render_store=RenderStore())
    projection.context = SimpleNamespace(silent_console=True, interrupt_level=0, hard_interrupted=False)
    working = WorkingRound(projection=projection, model="model", index=1)
    working.set_usage(usage={"input_tokens": 1580000, "output_tokens": 10, "cache_read_tokens": cached}, stream_index=1)
    output = StringIO()
    Console(file=output, width=120).print(working.render())
    assert f"↑{expected}" in output.getvalue()
    assert working.input_tokens == 1580000


@pytest.mark.parametrize("cached, expected", [(100, 0), (0, 100), (40, 60)])
def test_headless_and_export_input_exclude_cache(cached, expected):
    """Keep headless and exported input counts consistent at cache boundaries"""
    projection = HeadlessProjection()
    projection.emit(event=ModelResponseReceived(text="answer", usage={"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": cached}))
    assert projection.input_tokens == 100
    assert projection.responses[0]["input_tokens"] == expected
    metadata = _assistant_meta(message=Message(role="assistant", content="answer", usage={"input": 100, "output": 10, "cache_read": cached}))
    assert f"↑{expected} ↓10" in metadata
