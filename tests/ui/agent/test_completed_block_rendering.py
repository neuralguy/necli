from io import StringIO
from threading import get_ident
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

from necli.interfaces.cli.ui.agent import plan_view, replay, stream_blocks
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.agent.tool_view import render_md_panel
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


@pytest.mark.asyncio
async def test_live_compression_formats_full_summary_off_the_ui_loop(monkeypatch, bound_ui_settings):
    """Render Markdown on another thread and publish finished text on the UI thread"""
    loop_thread = get_ident()
    render_threads = []
    writes = []
    render_markdown = ResponseMarkdown.__rich_console__

    def record_render(self, console, options):
        """Capture the thread performing actual Markdown layout"""
        render_threads.append(get_ident())
        yield from render_markdown(self, console=console, options=options)

    class CompressionShell:
        """Capture finished scrollback output without a physical terminal"""

        def print_block_raw(self, *, text):
            """Record the rendered text and the publishing thread"""
            writes.append((get_ident(), text))

    monkeypatch.setattr(target=ResponseMarkdown, name="__rich_console__", value=record_render)
    monkeypatch.setattr(target=replay, name="_replay_color_system", value=lambda: None)
    token = bind_shell(shell=CompressionShell())

    try:
        await replay.print_compressed_marker(summary="**Start of summary**\n\nEnd of summary")
    finally:
        reset_shell(token=token)

    assert len(render_threads) == 1
    assert render_threads[0] != loop_thread
    [(write_thread, output)] = writes
    assert write_thread == loop_thread
    lines = [Text.from_ansi(line).plain.strip() for line in output.splitlines()]
    assert [line for line in lines if line.endswith("of summary")] == ["Start of summary", "End of summary"]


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


@pytest.mark.parametrize("marker", ["-", "1."])
@pytest.mark.parametrize("mode", ["stream", "replay"])
def test_list_after_paragraph_has_one_blank_row(bound_ui_settings, marker, mode):
    """Keep one separator before lists through actual terminal output routes"""
    output = StringIO()
    terminal = Console(file=output, width=80, color_system=None)
    shell = ShellOutputMixin()
    shell.app = None
    shell.term = terminal
    shell._static_tail_blank = True
    projection = CliAgentProjection()
    shell._dynamic = {}
    shell._dynamic_order = []
    shell._dynamic_version = 0
    shell.overlay = None
    shell.invalidate = Mock()
    text = f"Introduction\n\n{marker} First item\n{marker} Second item"
    token = bind_shell(shell=shell)

    try:
        with use_cli_projection(projection=projection):
            if mode == "stream":
                streamer = stream_blocks.BlockStreamer(console=terminal, projection=projection)
                streamer.update(full_text="Introduction")
                streamer.update(full_text=text)
                streamer.finalize()
            else:
                shell.print_block(renderable=render_md_panel(text=text))
    finally:
        reset_shell(token=token)

    lines = [line.rstrip() for line in output.getvalue().splitlines()]
    assert lines[0].endswith("Introduction")
    assert lines[1] == ""
    assert lines[2].endswith("First item")
    assert lines[3].endswith("Second item")
    assert len(lines) == 4


@pytest.mark.parametrize("text", [
    "- First\n  - Nested\n\n- Second",
    "3. First\n\n4. Second",
    "Introduction\n\n- First\n\n- Second",
    "```text\n\nFirst\n\n\nSecond\n```",
])
def test_markdown_preserves_internal_spacing(bound_ui_settings, text):
    """Remove only the leading list separator without changing internal Markdown layout"""
    terminal = Console(file=StringIO(), width=80, color_system=None)

    with terminal.capture() as original:
        terminal.print(Markdown(markup=text))

    with terminal.capture() as rendered:
        terminal.print(ResponseMarkdown(markup=text))

    assert rendered.get() == original.get()

    with terminal.capture() as streamed:
        terminal.print(ResponseMarkdown(markup=text, leading_list_space=False))

    assert streamed.get() == original.get().lstrip("\n")
