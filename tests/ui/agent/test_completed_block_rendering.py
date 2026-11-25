from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text

from necli.interfaces.cli.ui.agent import plan_view, stream_blocks
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


@pytest.mark.parametrize("destination", ["shell", "capture", "console"])
@pytest.mark.parametrize("is_first", [False, True])
def test_completed_block_renders_once_at_output_destination(
    monkeypatch, bound_ui_settings, destination, is_first,
):
    """Render completed Markdown once through the real projection output route"""
    output = StringIO()
    terminal = Console(file=output, width=80, color_system=None)
    source = Console(file=StringIO(), width=20, color_system=None)
    source_print = Mock(wraps=source.print)
    terminal_print = Mock(wraps=terminal.print)
    monkeypatch.setattr(target=source, name="print", value=source_print)
    monkeypatch.setattr(target=terminal, name="print", value=terminal_print)
    decode_ansi = Mock(side_effect=AssertionError("Completed blocks must not decode ANSI"))
    monkeypatch.setattr(target=Text, name="from_ansi", value=decode_ansi)
    projection = CliAgentProjection()
    shell = None

    if destination == "shell":
        shell = ShellOutputMixin()
        shell.app = None
        shell.term = terminal
        shell._static_tail_blank = True
    elif destination == "capture":
        projection.static_capture = terminal
    else:
        monkeypatch.setattr(target=plan_view, name="console", value=terminal)

    renders = []
    render_markdown = stream_blocks.ResponseMarkdown.__rich_console__

    def record_render(self, console, options):
        """Count actual Markdown rendering at its destination width"""
        renders.append(options.max_width)
        yield from render_markdown(self, console=console, options=options)

    monkeypatch.setattr(
        target=stream_blocks.ResponseMarkdown, name="__rich_console__", value=record_render,
    )
    streamer = stream_blocks.BlockStreamer(console=source, projection=projection)
    token = bind_shell(shell=shell)

    try:
        with use_cli_projection(projection=projection):
            streamer._print_block(
                block_text="**Alpha**\nContinuation `beta` with the complete response text",
                is_first=is_first,
            )
    finally:
        reset_shell(token=token)

    words = output.getvalue().split()

    if is_first:
        words = words[1:]

    assert words == ["Alpha", "Continuation", "beta", "with", "the", "complete", "response", "text"]
    assert renders == [80]
    terminal_print.assert_called_once()
    source_print.assert_not_called()
    decode_ansi.assert_not_called()
    assert streamer._emitted_any


def test_empty_completed_block_does_not_emit_output(monkeypatch, bound_ui_settings):
    """Keep whitespace-only blocks out of scrollback and spacing state"""
    emit = Mock()
    monkeypatch.setattr(target=stream_blocks, name="print_block", value=emit)
    streamer = stream_blocks.BlockStreamer(console=Console(file=StringIO()))
    streamer._print_block(block_text=" \n\t", is_first=False)
    emit.assert_not_called()
    assert not streamer._emitted_any
