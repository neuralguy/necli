from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.panel import Panel
from rich.text import Text

from necli.interfaces.cli.ui import rendering
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown
from necli.interfaces.cli.ui.rendering import RichBridge


def fresh_console_output(*, renderable, width, color_system):
    """Reproduce the previous conversion path with an independent console"""
    output = StringIO()
    console = Console(
        file=output,
        width=max(8, width),
        force_terminal=True,
        color_system=color_system,
        soft_wrap=False,
        legacy_windows=False,
        highlight=False,
    )
    console.print(renderable, end="")
    return output.getvalue()


@pytest.mark.parametrize("color_system", ["truecolor", "256", "standard"])
def test_reused_console_matches_fresh_output_across_widths(color_system, bound_ui_settings):
    """Preserve complete ANSI output without retaining preceding render content"""
    bridge = RichBridge(color_system=color_system)
    renderables = [
        Text("Привет 世界 " * 8, style="bold underline"),
        Panel(Text("First\nSecond")),
        ResponseMarkdown("# Heading\n\n**Strong** and `inline`\n\n- one\n- two"),
        ResponseMarkdown("```python\nprint('hello')\n```\n\n| Key | Value |\n| --- | --- |\n| A | B |"),
        Group(Text("One"), Text("Two", style="italic")),
        Text(""),
        Text("Final"),
    ]

    for width in [80, 12, 120, 1, 40, 80]:
        for renderable in renderables:
            assert bridge.to_ansi(renderable=renderable, width=width) == fresh_console_output(
                renderable=renderable, width=width, color_system=color_system
            )


def test_console_is_constructed_once_per_bridge(monkeypatch):
    """Avoid console construction during repeated conversions and isolate bridge instances"""
    construct = Mock(wraps=Console)
    monkeypatch.setattr(target=rendering, name="Console", value=construct)
    first = RichBridge(color_system="standard")
    second = RichBridge(color_system="truecolor")

    for width in [8, 40, 80]:
        assert first.to_ansi(renderable=Text("First"), width=width) == "First"
        assert second.to_ansi(renderable=Text("Second"), width=width) == "Second"

    assert construct.call_count == 2
    assert first.color_system == "standard"
    assert second.color_system == "truecolor"


def test_ansi_strings_bypass_console_capture():
    """Keep pre-rendered strings unchanged between Rich conversions"""
    bridge = RichBridge()
    assert bridge.to_ansi(renderable=Text("Before"), width=80) == "Before"
    assert bridge.to_ansi(renderable="\x1b[1mRaw\x1b[0m\n", width=1) == "\x1b[1mRaw\x1b[0m\n"
    assert bridge.to_ansi(renderable="", width=80) == ""
    assert bridge.to_ansi(renderable=Text("After"), width=80) == "After"


def test_reused_console_refreshes_markdown_theme(bound_ui_settings):
    """Read changed Markdown styles and restore temporary themes after each conversion"""
    bridge = RichBridge()
    outputs = []

    for style in ["bold", "italic"]:
        bound_ui_settings.set_value(key="styles.inline_code", value=style)
        output = bridge.to_ansi(renderable=ResponseMarkdown("`value`"), width=40)
        assert output == fresh_console_output(
            renderable=ResponseMarkdown("`value`"), width=40, color_system="truecolor"
        )
        outputs.append(output)
        assert bridge.to_ansi(renderable=Text("plain", style="markdown.code"), width=40) == fresh_console_output(
            renderable=Text("plain", style="markdown.code"), width=40, color_system="truecolor"
        )

    assert outputs[0] != outputs[1]


class FailingRenderable:
    """Fail after yielding content to exercise capture cleanup"""

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Produce content using the rendering context before raising an error"""
        yield Text(f"{console.width}:{options.max_width}")
        raise RuntimeError("render failed")


def test_failed_render_does_not_contaminate_next_capture():
    """Propagate rendering errors and leave the bridge usable for subsequent output"""
    bridge = RichBridge()

    with pytest.raises(expected_exception=RuntimeError) as failure:
        bridge.to_ansi(renderable=FailingRenderable(), width=40)

    assert failure.value.args == ("render failed",)
    assert bridge.to_ansi(renderable=Text("Recovered"), width=80) == "Recovered"
