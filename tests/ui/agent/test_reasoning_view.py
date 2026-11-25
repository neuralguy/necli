import os
from io import StringIO

import pytest
from rich.console import Console

from necli.interfaces.cli.ui.agent import stream_view


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("width", [40, 80])
def test_reasoning_expansion_controls_visible_content(monkeypatch, live, expanded, width):
    monkeypatch.setattr(
        stream_view, "is_block_full", lambda **kwargs: expanded,
    )
    monkeypatch.setattr(
        stream_view.os, "get_terminal_size", lambda: os.terminal_size((width, 24)),
    )
    text = "First thought\n" + "More reasoning " * 20 + "\nFinal thought"

    if live:
        rendered = stream_view.render_live_group(reasoning_text=text)
    else:
        rendered = stream_view.render_reasoning_panel(text=text)

    output = StringIO()
    console = Console(file=output, width=width, height=24, color_system=None)
    console.print(rendered)
    rows = output.getvalue().rstrip("\n").splitlines()

    if expanded or width > 40:
        assert "First thought" in rows[0]

    if expanded:
        assert "Final thought" in output.getvalue()
    else:
        assert len(rows) == 1
        assert "Final thought" not in output.getvalue()


@pytest.mark.parametrize("text", ["", " \n "])
def test_empty_reasoning_has_no_output(text):
    """Keep blank thoughts out of static and streaming output"""
    output = StringIO()
    console = Console(file=output, width=80)
    console.print(stream_view.render_reasoning_panel(text=text), end="")
    console.print(stream_view.render_live_group(reasoning_text=text), end="")
    assert output.getvalue() == ""
