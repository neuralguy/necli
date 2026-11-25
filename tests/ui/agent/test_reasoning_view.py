import os
from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from necli.interfaces.cli.ui.agent import stream_view
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("width", [40, 80])
def test_reasoning_has_only_content(monkeypatch, live, expanded, width):
    """Render styled compact thoughts or full thoughts without a heading"""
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
    rows = output.getvalue().strip().splitlines()

    if expanded or width > 40:
        assert "First thought" in rows[0]

    assert "Thinking" not in output.getvalue()
    assert "Размышление" not in output.getvalue()
    assert rows[0].startswith(ui_for_render().get(path="symbols.thinking_emoji") + " ")
    assert "⎿" not in output.getvalue()

    if expanded:
        assert len(rows) > 1
        assert "Final thought" in output.getvalue()
    else:
        assert len(rows) == 1
        assert "Final thought" not in output.getvalue()
        assert "ctrl+o" in rows[0].lower()

        if live:
            rendered = rendered.renderables[0]

        assert isinstance(rendered, Text)
        assert any(
            span.style == ui_for_render().get(path="styles.thought")
            for span in rendered.spans
        )


@pytest.mark.parametrize("text", ["", " \n "])
def test_empty_reasoning_has_no_output(text):
    """Keep blank thoughts out of static and streaming output"""
    output = StringIO()
    console = Console(file=output, width=80)
    console.print(stream_view.render_reasoning_panel(text=text), end="")
    console.print(stream_view.render_live_group(reasoning_text=text), end="")
    assert output.getvalue() == ""
