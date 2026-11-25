import asyncio
import os
import sys
import tty
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.input import create_pipe_input

from necli.interfaces.cli.ui.focus import is_terminal_focused, wrap_input_for_focus_tracking
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.terminal import TerminalBackground


class TerminalOutput(StringIO):
    """Capture control output from an interactive terminal"""

    def isatty(self) -> bool:
        """Report an interactive output stream"""
        return True


@pytest.mark.parametrize("terminator", ["\x07", "\x1b\\"])
def test_fragmented_reply_preserves_keyboard_and_restores(terminator):
    """Consume every split of a color reply while preserving surrounding keys"""
    reply = f"\x1b]11;rgb:1234/5678/9abc{terminator}"

    for split in range(1, len(reply)):
        output = TerminalOutput()
        background = TerminalBackground(output=output)
        background.update(color="#0f161d")
        assert output.getvalue() == "\x1b]11;?\x1b\\"

        with create_pipe_input() as input:
            parser = input.vt100_parser
            background.feed(data="before" + reply[:split], forward=parser.feed)
            background.feed(data=reply[split:] + "after", forward=parser.feed)
            parser.flush()
            assert "".join(key.data for key in input.read_keys()) == "beforeafter"

        background.update(color="#0f161d")
        background.update(color="#0f161d")
        background.update(color="#123456")
        background.restore()
        background.restore()
        background.update(color="#ffffff")
        assert output.getvalue() == (
            "\x1b]11;?\x1b\\\x1b]11;#0f161d\x1b\\"
            "\x1b]11;#123456\x1b\\\x1b]11;rgb:1234/5678/9abc\x1b\\"
        )


def test_redirected_output_and_late_reply_do_not_change_background(monkeypatch):
    """Leave unsupported outputs unchanged and reject a response after the deadline"""
    output = StringIO()
    background = TerminalBackground(output=output)
    background.update(color="#0f161d")
    background.restore()
    assert output.getvalue() == ""
    output = TerminalOutput()
    background = TerminalBackground(output=output)
    monkeypatch.setattr("necli.interfaces.cli.ui.terminal.time.monotonic", lambda: 10.0)
    background.update(color="#0f161d")
    monkeypatch.setattr("necli.interfaces.cli.ui.terminal.time.monotonic", lambda: 12.0)
    received = []
    background.feed(data="\x1b]11;rgb:0000/0000/0000\x07", forward=received.append)
    background.update(color="#0f161d")
    background.restore()
    assert output.getvalue() == "\x1b]11;?\x1b\\"
    assert received == []


def test_focus_sequences_survive_background_filter():
    """Preserve focus tracking around background responses"""
    background = TerminalBackground(output=TerminalOutput())

    with create_pipe_input() as input:
        wrap_input_for_focus_tracking(base_input=input)
        background.feed(data="\x1b[Ifocus", forward=input.vt100_parser.feed)
        assert is_terminal_focused() is True
        assert "".join(key.data for key in input.read_keys()) == "focus"


def test_escape_timeout_and_other_sequences():
    """Keep standalone Escape and unrelated terminal sequences in keyboard input"""
    background = TerminalBackground(output=TerminalOutput())
    received = []
    background.feed(data="\x1b", forward=received.append)
    assert received == []
    background.flush(forward=received.append)
    background.feed(data="\x1b[Atext", forward=received.append)
    assert "".join(received) == "\x1b\x1b[Atext"


@pytest.mark.parametrize("failure", [None, RuntimeError, asyncio.CancelledError])
@pytest.mark.asyncio
async def test_shell_restores_after_completion_failure_or_cancellation(failure):
    """Restore the captured background on every application task exit path"""
    output = TerminalOutput()
    background = TerminalBackground(output=output)
    background.update(color="#0f161d")
    background.feed(data="\x1b]11;rgb:aaaa/bbbb/cccc\x07", forward=lambda data: None)
    background.update(color="#0f161d")
    owner = SimpleNamespace(
        app=SimpleNamespace(run_async=AsyncMock(side_effect=failure)),
        _terminal_background=background,
    )

    if failure is None:
        await Shell._run_app(self=owner)
    else:
        with pytest.raises(failure):
            await Shell._run_app(self=owner)

    assert output.getvalue().endswith("\x1b]11;rgb:aaaa/bbbb/cccc\x1b\\")


@pytest.mark.asyncio
async def test_ticker_previews_overlay_background_and_restores_active_theme(monkeypatch):
    """Apply temporary overlay colors and resume the active background after closing"""
    output = TerminalOutput()
    background = TerminalBackground(output=output)
    background.update(color="#0f161d")
    background.feed(data="\x1b]11;rgb:aaaa/bbbb/cccc\x07", forward=lambda data: None)
    overlay = SimpleNamespace(background_color=Mock(return_value="#123456"))
    owner = SimpleNamespace(
        _terminal_background=background,
        _stopped=asyncio.Event(),
        _confirm_exit_until=None,
        _animating=lambda: False,
        app=SimpleNamespace(is_running=True),
        overlay=overlay,
        ui=SimpleNamespace(settings=SimpleNamespace(get=Mock(return_value="#0f161d"))),
    )
    steps = iter(["#654321", None, "close", "stop"])

    async def advance(delay):
        """Advance preview selection, clear filtering and close the overlay between ticks"""
        assert delay == 0.25
        step = next(steps)

        if step == "stop":
            owner._stopped.set()
        elif step == "close":
            owner.overlay = None
        else:
            overlay.background_color.return_value = step

    monkeypatch.setattr(target=asyncio, name="sleep", value=advance)
    await Shell._ticker(self=owner)
    assert output.getvalue() == (
        "\x1b]11;?\x1b\\\x1b]11;#123456\x1b\\"
        "\x1b]11;#654321\x1b\\\x1b]11;#0f161d\x1b\\"
    )
    background.restore()
    assert output.getvalue().endswith("\x1b]11;rgb:aaaa/bbbb/cccc\x1b\\")


@pytest.mark.skipif(sys.platform == "win32", reason="Requires a POSIX pseudo-terminal")
def test_osc_round_trip_over_pseudo_terminal():
    """Exchange query, response, theme changes and restoration through real TTY descriptors"""
    master, slave = os.openpty()
    tty.setraw(fd=slave)

    try:
        with os.fdopen(os.dup(slave), mode="w", buffering=1) as output:
            background = TerminalBackground(output=output)
            background.update(color="#0f161d")
            assert os.read(master, 1024) == b"\x1b]11;?\x1b\\"

            with create_pipe_input() as input:
                with input.raw_mode():
                    os.write(master, b"\x1b]11;rgb:1111/2222/3333\x07\n")
                    response = os.read(slave, 1024).decode().rstrip("\n")
                background.feed(data=response, forward=input.vt100_parser.feed)
                assert input.read_keys() == []

            background.update(color="#0f161d")
            assert os.read(master, 1024) == b"\x1b]11;#0f161d\x1b\\"
            background.update(color="#123456")
            assert os.read(master, 1024) == b"\x1b]11;#123456\x1b\\"
            background.restore()
            assert os.read(master, 1024) == b"\x1b]11;rgb:1111/2222/3333\x1b\\"
    finally:
        os.close(master)
        os.close(slave)
