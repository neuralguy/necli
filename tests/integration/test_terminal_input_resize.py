import os
import signal
import struct
import sys

import pytest

fcntl = pytest.importorskip(modname="fcntl", reason="POSIX terminal required")
termios = pytest.importorskip(modname="termios", reason="POSIX terminal required")

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.slow
def test_multiline_draft_remains_editable_after_terminal_resize(tmp_path):
    """Render a draft in a shrunken terminal and submit it without losing any lines"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("", [("finish", {})]))
    draft = "\n".join([*[f"Draft input line {index}" for index in range(9)], "DRAFT_END"])
    rig.start()

    try:
        os.write(rig.master, f"\x1b[200~{draft}\x1b[201~".encode())
        rig.until(predicate=lambda: b"DRAFT_END" in rig.output)
        offset = len(rig.output)
        fcntl.ioctl(rig.master, termios.TIOCSWINSZ, struct.pack("HHHH", 3, 35, 0, 0))
        os.kill(rig.process.pid, signal.SIGWINCH)

        def resized_input_was_drawn():
            """Wait for the draft to be repainted rather than sending Enter blindly"""
            return b"DRAFT_END" in rig.output[offset:]

        rig.until(predicate=resized_input_was_drawn)
        rig.send(text=" edited")
        rig.until(predicate=lambda: len(rig.requests) == 1)
        messages = [message["content"] for message in rig.requests[0]["messages"] if message["role"] == "user"]
        assert messages[-1] == f"{draft} edited"
        assert b"Window too small" not in rig.output[offset:]
    finally:
        rig.close()
