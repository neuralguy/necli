import shlex
import shutil
import subprocess
import sys
import uuid
from io import StringIO

import pytest

from necli.interfaces.cli.ui.agent.replay import clear_terminal


def test_replay_clears_screen_before_scrollback(monkeypatch):
    """Erase visible rows before discarding any scrollback created by that erase"""
    output = StringIO()
    monkeypatch.setattr(target=sys, name="__stdout__", value=output)

    clear_terminal()

    assert output.getvalue() == "\x1b[2J\x1b[H\x1b[3J"


@pytest.mark.integration
def test_replay_clear_discards_visible_rows_and_scrollback_in_tmux():
    """Keep old visible rows out of terminal history after replay clearing"""
    tmux = shutil.which(cmd="tmux")

    if tmux is None:
        pytest.skip(reason="Terminal emulator requires tmux")

    socket = f"replay-clear-{uuid.uuid4().hex}"
    command = [tmux, "-L", socket]
    program = (
        "import subprocess, sys; "
        "from necli.interfaces.cli.ui.agent.replay import clear_terminal; "
        "sys.stdout.write('OLD_TERMINAL_ROW\\n' * 60); sys.stdout.flush(); "
        "clear_terminal(); "
        "sys.stdout.write('RESTORED_HISTORY\\n'); sys.stdout.flush(); "
        f"subprocess.run(args={command + ['wait-for', '-S', 'ready']!r}, check=True); "
        "sys.stdin.read()"
    )

    try:
        subprocess.run(
            args=command + [
                "new-session", "-d", "-s", "replay", "-x", "80", "-y", "24",
                shlex.join(split_command=[sys.executable, "-c", program]),
            ],
            check=True, timeout=5,
        )
        subprocess.run(args=command + ["wait-for", "ready"], check=True, timeout=10)
        captured = subprocess.run(
            args=command + ["capture-pane", "-p", "-S", "-", "-t", "replay"],
            capture_output=True, text=True, check=True, timeout=5,
        )
        assert captured.stdout.rstrip().splitlines() == ["RESTORED_HISTORY"]
    finally:
        subprocess.run(args=command + ["kill-server"], check=True, timeout=5)
