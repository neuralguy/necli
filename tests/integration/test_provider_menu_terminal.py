import json
import os

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.slow
@pytest.mark.integration
def test_provider_menu_changes_streaming_and_returns_to_input(tmp_path):
    """Navigate provider settings in a real terminal and persist a streaming toggle"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("PROVIDER_MENU_READY", [("finish", {"text": "PROVIDER_MENU_READY"})]))

    try:
        rig.start(timeout=30)
        offset = len(rig.output)
        rig.send(text="/api")
        config = rig.home / "apis.json"
        base_url = json.loads(config.read_text())["providers"][0]["base_url"]
        rig.until(predicate=lambda: base_url.encode() in rig.output[offset:], timeout=15)
        assert base_url.encode() in rig.output[offset:]
        offset = len(rig.output)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: b"\x1b[?1049l" in rig.output[offset:], timeout=15)
        rig.until(predicate=lambda: b"127.0.0.1" in rig.output[offset:], timeout=15)
        os.write(rig.master, b"\x1b[B" * 5 + b"\r")
        rig.until(predicate=lambda: json.loads(config.read_text())["providers"][0]["streaming"] is False, timeout=15)
        assert json.loads(config.read_text())["providers"][0]["streaming"] is False
        offset = len(rig.output)
        os.write(rig.master, b"\x03")
        rig.until(predicate=lambda: b"\x1b[?1049h" in rig.output[offset:], timeout=15)
        offset = len(rig.output)
        os.write(rig.master, b"\x03")
        rig.until(predicate=lambda: b"\x1b[?1049l" in rig.output[offset:], timeout=15)
        rig.send(text="Confirm provider menu navigation")
        rig.until(predicate=lambda: len(rig.requests) > 0, timeout=20)
        assert "stream" not in rig.requests[-1]
        assert rig.requests[-1]["messages"][-1]["content"] == "Confirm provider menu navigation"

    finally:
        rig.close()
