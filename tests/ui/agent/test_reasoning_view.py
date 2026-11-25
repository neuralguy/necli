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


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("expanded", [False, True])
def test_space_separated_reasoning_parts_remain_on_one_line(monkeypatch, live, expanded):
    """Preserve spaces between streamed thoughts without forcing a line break"""
    monkeypatch.setattr(target=stream_view, name="is_block_full", value=lambda **kwargs: expanded)
    monkeypatch.setattr(
        target=stream_view.os, name="get_terminal_size",
        value=lambda: os.terminal_size((80, 24)),
    )
    text = "Patching extraction logic Preparing patch decoder"
    output = StringIO()
    console = Console(file=output, width=80, height=24, color_system=None)

    if live:
        rendered = stream_view.render_live_group(reasoning_text=text)
    else:
        rendered = stream_view.render_reasoning_panel(text=text)

    console.print(rendered)

    assert [row.strip().split(maxsplit=1)[-1] for row in output.getvalue().splitlines()] == [text]


@pytest.mark.parametrize("text", ["", " \n "])
def test_empty_reasoning_has_no_output(text):
    """Keep blank thoughts out of static and streaming output"""
    output = StringIO()
    console = Console(file=output, width=80)
    console.print(stream_view.render_reasoning_panel(text=text), end="")
    console.print(stream_view.render_live_group(reasoning_text=text), end="")
    assert output.getvalue() == ""
