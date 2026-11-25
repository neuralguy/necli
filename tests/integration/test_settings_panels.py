from __future__ import annotations

import time

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_checkpoint94_terminal_menu_interrupts import _config, _key, _on_menu


def test_proxy_panel_save_cancel_and_clear_in_terminal(tmp_path):
    """Persist proxy edits and return from cancelled input before clearing"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    try:
        rig.start(timeout=60)
        rig.send(text="/proxy")
        _on_menu(rig=rig, marker="Proxy for API requests")
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker="Proxy URL")
        _key(rig=rig, text="socks5://localhost:1080\r")
        rig.until(predicate=lambda: _config(rig=rig).get("proxy") == "socks5://localhost:1080")
        time.sleep(0.3)
        _key(rig=rig, text="\r")
        time.sleep(0.3)
        _key(rig=rig, text="https://unsaved.invalid\x1b")
        time.sleep(0.5)
        assert _config(rig=rig).get("proxy") == "socks5://localhost:1080"
        _key(rig=rig, text="\x1b[B\r")
        rig.until(predicate=lambda: _config(rig=rig).get("proxy") == "")
        _key(rig=rig, text="\x1b")
    finally:
        rig.close()


def test_params_panel_edit_cancel_toggle_and_effort_in_terminal(tmp_path):
    """Exercise parameter input, cancelled input, toggles, and nested selection"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    try:
        rig.start(timeout=60)
        rig.send(text="/params")
        _on_menu(rig=rig, marker="Generation parameters")
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker="New temperature")
        rig.output.clear()
        _key(rig=rig, text="1.25\r")
        rig.until(predicate=lambda: _config(rig=rig).get("temperature") == 1.25)
        _on_menu(rig=rig, marker="Generation parameters")
        rig.output.clear()
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker="New temperature")
        rig.output.clear()
        _key(rig=rig, text="0.25\x1b")
        _on_menu(rig=rig, marker="Generation parameters")
        assert _config(rig=rig).get("temperature") == 1.25
        rig.output.clear()
        _key(rig=rig, text="\x1b[B" * 4 + "\r")
        rig.until(predicate=lambda: _config(rig=rig).get("pro") is True)
        _on_menu(rig=rig, marker="Generation parameters")
        rig.output.clear()
        _key(rig=rig, text="\x1b[A\r")
        _on_menu(rig=rig, marker="Reasoning Effort")
        _key(rig=rig, text="\x1b[B\r")
        rig.until(predicate=lambda: _config(rig=rig).get("reasoning_effort") == "low")
        _key(rig=rig, text="\x1b")
    finally:
        rig.close()
