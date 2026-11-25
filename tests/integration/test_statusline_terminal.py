import json
import os
import signal
import struct
import time

import pytest
import tomlkit

from necli.interfaces.cli.ui.overlays import strip_ansi
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

fcntl = pytest.importorskip(modname="fcntl", reason="POSIX terminal required")
termios = pytest.importorskip(modname="termios", reason="POSIX terminal required")

pytestmark = pytest.mark.slow


def test_statusline_toggles_persist_and_terminal_remains_usable(tmp_path):
    """Toggle status preferences in the real terminal and complete a normal model request"""
    rig = TerminalRig(
        tmp_path=tmp_path,
        responder=lambda _: ("", [("finish", {"text": "STATUSLINE_TURN_DONE"})]),
    )

    try:
        rig.start(timeout=30)
        appearance = rig.home / "ui.toml"

        def saved_status():
            """Read the persisted status-line override instead of rendered decorations"""
            return tomlkit.parse(string=appearance.read_text(encoding="utf-8")).get("statusline", {})

        def toggle_master(*, enabled):
            """Confirm the master row when the overlay is ready and await its saved value"""
            last_enter = 0.0

            def accepted():
                """Wait for persisted state while delivering Enter to the current master row"""
                nonlocal last_enter

                if saved_status().get("enabled") == enabled:
                    return True

                now = time.monotonic()

                if now - last_enter >= 0.25:
                    os.write(rig.master, b"\r")
                    last_enter = now

                return False

            rig.until(predicate=accepted, timeout=15)

        def close_menu():
            """Await an input-loop command acknowledgment after cancelling the overlay"""
            os.write(rig.master, b"\x03")
            offset = len(rig.output)
            last_probe = 0.0

            def input_ready():
                """Retry the local probe if its first submission reached the closing overlay"""
                nonlocal last_probe
                output = rig.output[offset:]

                if (
                    b"Command /statusline_input_probe not found. See /help." in output
                    or "Команда /statusline_input_probe не найдена".encode() in output
                ):
                    return True

                now = time.monotonic()

                if now - last_probe >= 0.25:
                    rig.send(text="/statusline_input_probe")
                    last_probe = now

                return False

            rig.until(predicate=input_ready, timeout=15)

        rig.send(text="/statusline")
        toggle_master(enabled=False)
        os.write(rig.master, b"\x1b[B\r")
        rig.until(predicate=lambda: saved_status().get("provider") is False, timeout=15)
        close_menu()
        assert dict(saved_status()) == {"enabled": False, "provider": False}
        assert rig.requests == []
        rig.send(text="/statusline")
        start = len(rig.output)
        toggle_master(enabled=True)
        rig.until(
            predicate=lambda: "[demo-model · 42.5$]" in strip_ansi(s=rig.output[start:].decode(errors="replace")),
            timeout=15,
        )
        start = len(rig.output)
        os.write(rig.master, b"\x1b[B\r")
        rig.until(predicate=lambda: saved_status().get("provider") is True, timeout=15)
        fcntl.ioctl(rig.master, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 119, 0, 0))
        os.kill(rig.process.pid, signal.SIGWINCH)
        rig.until(
            predicate=lambda: "[demo-provider · demo-model · 42.5$]" in strip_ansi(s=rig.output[start:].decode(errors="replace")),
            timeout=15,
        )
        preview = strip_ansi(s=rig.output[start:].decode(errors="replace"))
        assert "🗩 12" in preview
        assert "main" in preview
        assert "sub" in preview
        assert "demo-branch +10 ~3 -2" in preview
        assert "queued 2" in preview
        close_menu()
        assert dict(saved_status()) == {"enabled": True, "provider": True}
        rig.send(text="check statusline changes")

        def answer_recorded():
            """Wait for the completed answer to be saved in the session history"""
            for history in (rig.home / "sessions").glob(pattern="*/history.json"):
                messages = json.loads(s=history.read_text(encoding="utf-8"))["messages"]
                answers = [message["content"] for message in messages if message.get("role") == "assistant"]

                if "STATUSLINE_TURN_DONE" in answers:
                    assert answers == ["", "STATUSLINE_TURN_DONE"]
                    return True

            return False

        rig.until(predicate=answer_recorded, timeout=20)
        assert len(rig.requests) == 1
        assert rig.requests[0]["messages"][-1]["content"] == "check statusline changes"

    finally:
        rig.close()
