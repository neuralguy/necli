import io
import sys
from collections import deque
from types import SimpleNamespace

from rich.console import Console
from rich.panel import Panel

from necli.interfaces.cli.ui import shell_output
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


def test_clear_terminal_starts_next_block_at_top(monkeypatch):
    """Clear previous terminal output without adding a leading blank row"""
    output = io.StringIO()
    shell = ShellOutputMixin()
    shell.app = None
    shell.term = Console(file=output, width=40, color_system=None)
    shell._static_tail_blank = False
    monkeypatch.setattr(target=sys, name="__stdout__", value=output)
    shell.clear_terminal()
    shell.print_block(renderable=Panel(renderable="new session"))
    shell.ensure_static_blank()

    assert output.getvalue().startswith("\x1b[2J\x1b[H\x1b[3J")
    assert not output.getvalue()[len("\x1b[2J\x1b[H\x1b[3J"):].startswith("\n")
    assert shell.static_tail_blank()


def test_clear_terminal_and_panel_share_static_flush(monkeypatch):
    """Queue clearing and the welcome panel in one terminal-safe flush"""
    output = io.StringIO()
    scheduled = []
    shell = ShellOutputMixin()
    shell.app = SimpleNamespace()
    shell._loop = None
    shell.overlay = None
    shell._static_queue = deque()
    shell._static_flush_pending = False
    shell._static_tail_blank = False
    shell.term = Console(file=output, width=40, color_system=None)
    monkeypatch.setattr(target=sys, name="__stdout__", value=output)
    monkeypatch.setattr(
        target=shell_output,
        name="get_app_or_none",
        value=lambda: shell.app,
    )
    monkeypatch.setattr(
        target=shell_output,
        name="run_in_terminal",
        value=lambda callback: scheduled.append(callback),
    )
    shell.clear_terminal()
    shell.print_block(renderable=Panel(renderable="new session"))

    assert not output.getvalue()
    assert len(scheduled) == 1
    scheduled[0]()
    assert output.getvalue().startswith("\x1b[2J\x1b[H\x1b[3J")
    assert "new session" in output.getvalue()
    assert not shell._static_queue
    assert not shell._static_flush_pending
