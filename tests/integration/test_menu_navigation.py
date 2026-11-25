import os
import sys
import time

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
def test_interface_menu_returns_to_selected_notifications_row(tmp_path):
    """Reopen the same submenu with Enter after returning through Escape"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda payload: ("UNUSED", []))
    try:
        rig.start(timeout=45)
        rig.send(text="/ui")
        rig.until(predicate=lambda: b"Interface settings" in rig.output)
        os.write(rig.master, b"\x1b[B\r")
        rig.until(predicate=lambda: b"Desktop notifications" in rig.output and b"Off" in rig.output)
        time.sleep(0.2)
        os.write(rig.master, b"\x1b")
        time.sleep(0.4)
        rig.output.clear()
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: b"Desktop notifications" in rig.output and b"Off" in rig.output)
        assert b"Theme preview" not in rig.output
    finally:
        rig.close()
