import sys

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_checkpoint94_terminal_menu_interrupts import _config, _key, _on_menu


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
def test_interface_menu_returns_to_selected_notifications_row(tmp_path):
    """Toggle notifications inline and preserve the selected parent row"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda payload: ("UNUSED", []))
    try:
        rig.start(timeout=45)
        rig.send(text="/ui")
        _on_menu(rig=rig, marker="Interface settings")
        assert _config(rig=rig).get("notifications_enabled") is False
        _key(rig=rig, text="\x1b[B\r")
        rig.until(predicate=lambda: _config(rig=rig).get("notifications_enabled") is True)
        _key(rig=rig, text="\r")
        rig.until(predicate=lambda: _config(rig=rig).get("notifications_enabled") is False)
        assert not rig.requests
    finally:
        rig.close()
