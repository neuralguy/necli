from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text

from necli.interfaces.cli.ui.agent import stream_blocks
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


class LiveShell(ShellOutputMixin):
    """Exercise live output through the production ANSI conversion path"""

    def __init__(self, *, settings):
        """Initialize dynamic output without an interactive application"""
        self._dynamic = {}
        self._dynamic_order = []
        self._dynamic_version = 0
        self._dyn_cache = None
        self._static_tail_blank = True
        self.overlay = None
        self.app = None
        self.bridge = RichBridge()
        self.ui = SimpleNamespace(settings=settings)
        self.width = 80

    def _width(self):
        """Return the current terminal width"""
        return self.width

    def _term_rows(self):
        """Return the terminal height"""
        return 24

    def _dynamic_row_budget(self):
        """Allow the complete response in test output"""
        return 1000

    def invalidate(self):
        """Accept redraw requests without scheduling application frames"""
        pass


@pytest.fixture
def live_stream(monkeypatch, bound_ui_settings):
    """Bind the block streamer to real shell rendering and a controlled clock"""
    clock = SimpleNamespace(now=10.0)
    shell = LiveShell(settings=bound_ui_settings)
    printed = []
    monkeypatch.setattr(target=stream_blocks.time, name="monotonic", value=lambda: clock.now)
    monkeypatch.setattr(target=stream_blocks, name="get_shell", value=lambda: shell)
    monkeypatch.setattr(target=stream_blocks, name="print_block", value=lambda *, renderable: printed.append(renderable))
    streamer = stream_blocks.BlockStreamer(console=Console(width=shell.width))
    return streamer, shell, clock, printed


def test_growing_block_reuses_parsed_and_rendered_output(live_stream, monkeypatch):
    """Skip both Markdown parsing and Rich rendering until the redraw interval expires"""
    streamer, shell, clock, _ = live_stream
    parse = Mock(wraps=streamer._make_renderable)
    monkeypatch.setattr(target=streamer, name="_make_renderable", value=parse)
    renders = []
    render_markdown = stream_blocks.ResponseMarkdown.__rich_console__

    def record_render(self, console, options):
        """Record actual Markdown rendering while retaining its production implementation"""
        renders.append(self)
        yield from render_markdown(self, console=console, options=options)

    monkeypatch.setattr(target=stream_blocks.ResponseMarkdown, name="__rich_console__", value=record_render)
    paragraph = "**streaming** " * 1500
    streamer.update(full_text="Introduction\n\n" + paragraph)
    first = shell._dynamic_ansi()
    parse.reset_mock()
    renders.clear()
    clock.now = 10.1
    streamer.update(full_text="Introduction\n\n" + paragraph + "latest")
    assert shell._dynamic_ansi() == first
    parse.assert_not_called()
    assert renders == []
    clock.now = 10.16
    refreshed = Text.from_ansi(text=shell._dynamic_ansi()).plain
    assert refreshed.split() == ["streaming"] * 1500 + ["latest"]
    parse.assert_called_once()
    assert len(renders) == 1
    clock.now = 11.0
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain == refreshed
    parse.assert_called_once()
    assert len(renders) == 1


def test_redraw_interval_includes_rendering_time(live_stream, monkeypatch):
    """Measure the throttle interval from completion of the preceding render"""
    streamer, shell, clock, _ = live_stream
    convert = RichBridge.to_ansi

    def slow_conversion(self, renderable, width):
        """Advance the clock while converting a Rich object"""
        if not isinstance(renderable, str):
            clock.now += 0.02

        return convert(self, renderable=renderable, width=width)

    monkeypatch.setattr(target=RichBridge, name="to_ansi", value=slow_conversion)
    streamer.update(full_text="First")
    first = shell._dynamic_ansi()
    streamer.update(full_text="First latest")
    clock.now = 10.16
    assert shell._dynamic_ansi() == first
    clock.now = 10.18
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["First", "latest"]


@pytest.mark.parametrize("change", ["width", "appearance"])
def test_layout_changes_bypass_text_throttle(live_stream, monkeypatch, bound_ui_settings, change):
    """Refresh current text immediately when its width or appearance changes"""
    streamer, shell, clock, _ = live_stream
    streamer.update(full_text="First")
    shell._dynamic_ansi()
    clock.now = 10.01
    streamer.update(full_text="First latest")

    if change == "width":
        shell.width = 40
        streamer.console.width = shell.width
    else:
        revision = bound_ui_settings.appearance_revision()
        monkeypatch.setattr(target=bound_ui_settings, name="appearance_revision", value=lambda: revision + 1)

    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["First", "latest"]


def test_live_updates_reuse_bridge_across_changes_and_reset(live_stream, monkeypatch):
    """Keep the conversion console across growing text, viewport changes and new responses"""
    streamer, shell, clock, _ = live_stream
    construct = Mock(wraps=RichBridge)
    monkeypatch.setattr(target=stream_blocks, name="RichBridge", value=construct)
    streamer.update(full_text="First")
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-1:] == ["First"]
    clock.now += 1
    streamer.update(full_text="First latest")
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["First", "latest"]
    shell.width = 40
    streamer.console.width = shell.width
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["First", "latest"]
    streamer.reset()
    streamer.update(full_text="New response")
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["New", "response"]
    construct.assert_not_called()


@pytest.mark.parametrize("marker", ["-", "1."])
def test_live_list_has_one_separator_after_paragraph(live_stream, marker):
    """Keep one blank row between committed text and the live list in the shell"""
    streamer, shell, _, printed = live_stream
    streamer.update(full_text=f"Introduction\n\n{marker} First item")
    shell._static_tail_blank = False
    lines = Text.from_ansi(text=shell._dynamic_ansi()).plain.splitlines()
    assert len(printed) == 1
    assert lines[0] == ""
    assert lines[1].rstrip().endswith("First item")
    assert len(lines) == 2


def test_completed_blocks_and_finalize_bypass_throttle(live_stream):
    """Commit complete text and show a new block without retaining the throttled preview"""
    streamer, shell, clock, printed = live_stream
    streamer.update(full_text="First")
    shell._dynamic_ansi()
    clock.now = 10.01
    streamer.update(full_text="First latest\n\nSecond")
    first = RichBridge().to_ansi(renderable=printed[0], width=shell.width)
    assert Text.from_ansi(text=first).plain.split()[-2:] == ["First", "latest"]
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.strip() == "Second"
    streamer.update(full_text="First latest\n\nSecond latest")
    streamer.finalize()
    second = RichBridge().to_ansi(renderable=printed[1], width=shell.width)
    assert Text.from_ansi(text=second).plain.strip() == "Second latest"
    assert "block" not in shell._dynamic
    streamer.reset()
    streamer.update(full_text="New response")
    assert Text.from_ansi(text=shell._dynamic_ansi()).plain.split()[-2:] == ["New", "response"]
