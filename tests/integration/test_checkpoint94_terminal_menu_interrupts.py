from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux PTY required")


def _key(rig: TerminalRig, text: str) -> None:
    os.write(rig.master, text.encode())


def _config(rig: TerminalRig) -> dict:
    return json.loads((rig.home / "config.json").read_text())


def _on_menu(rig: TerminalRig, marker: str, timeout: float = 12) -> None:
    rig.until(lambda: marker.encode() in rig.output, timeout=timeout)


def test_mentor_can_be_disabled_through_real_menu_and_other_commands_still_work(tmp_path):
    rig = TerminalRig(tmp_path, lambda _: ("MENTOR_DISABLED_REPLY_94", []))
    config = _config(rig)
    config.update(mentor_enabled=True, mentor_provider="mock", mentor_model="mock")
    (rig.home / "config.json").write_text(json.dumps(config))
    rig.start()
    try:
        rig.send("/mentor")
        _on_menu(rig, "Automatic review")
        _key(rig, "\r")  # Disable mentor, first menu item.
        rig.until(lambda: _config(rig).get("mentor_enabled") is False)
        # ESC closes the still-open configuration menu. Normal agent operation
        # must resume rather than leave the input trapped by a stale overlay.
        _key(rig, "\x1b")
        time.sleep(0.25)
        rig.send("hello after mentor disable")
        rig.until(lambda: b"MENTOR_DISABLED_REPLY_94" in rig.output, timeout=15)
        assert b"hello after mentor disable" in json.dumps(rig.requests).encode()
    finally:
        rig.close()


def test_mentor_toggle_and_model_catalog_are_independent(tmp_path):
    """Toggle review and select a mentor model through the terminal"""
    rig = TerminalRig(tmp_path, lambda _: ("UNUSED", []))
    rig.start()

    try:
        rig.send("/mentor")
        _on_menu(rig=rig, marker="Automatic review")
        _key(rig=rig, text="\r")
        rig.until(lambda: _config(rig=rig).get("mentor_enabled") is True)
        _key(rig=rig, text="\r")
        rig.until(lambda: _config(rig=rig).get("mentor_enabled") is False)
        _key(rig=rig, text="\x1b[B\r")
        _on_menu(rig=rig, marker="type to search")
        _key(rig=rig, text="\r")
        rig.until(lambda: _config(rig=rig).get("mentor_model") == "mock")
        assert _config(rig=rig).get("mentor_enabled") is False
    finally:
        rig.close()


def test_mentor_panel_edits_rounds_and_opens_instructions(tmp_path):
    """Exercise setting rows and nested input through the real terminal"""
    rig = TerminalRig(tmp_path, lambda _: ("UNUSED", []))
    rig.start()

    try:
        rig.send("/mentor")
        _on_menu(rig=rig, marker="Automatic review")
        _on_menu(rig=rig, marker="Disabled")
        _on_menu(rig=rig, marker="Reset task")
        _key(rig=rig, text="\x1b[B\x1b[B\r")
        _on_menu(rig=rig, marker="Maximum review rounds")
        _key(rig=rig, text="3\r")
        rig.until(lambda: _config(rig=rig).get("mentor_max_rounds") == 3)
        time.sleep(0.3)
        _key(rig=rig, text="\x1b[B\x1b[B\x1b[B\r")
        _on_menu(rig=rig, marker="Always-on mentor instructions")
        _key(rig=rig, text="Unsaved instructions\x1b")
        time.sleep(0.5)
        assert _config(rig=rig).get("mentor_instructions", "") == ""
        _key(rig=rig, text="\x1b[B\x1b[B\x1b[B\r")
        time.sleep(0.3)
        _key(rig=rig, text="Check boundary cases\r")
        rig.until(lambda: _config(rig=rig).get("mentor_instructions") == "Check boundary cases")
    finally:
        rig.close()


def test_permissions_allow_all_process_overrides_old_persistent_read_deny(tmp_path):
    def responder(payload):
        if any(m.get("role") == "tool" for m in payload["messages"]):
            return "PERMISSIONS_GRANTED_94", []
        return "", [("read", {"path": "allowed94.txt"})]

    rig = TerminalRig(tmp_path, responder)
    config = _config(rig)
    config["tool_permissions"] = {"read": "deny", "*": "allow"}
    (rig.home / "config.json").write_text(json.dumps(config))
    (rig.work / "allowed94.txt").write_text("PERMITTED_CONTENT_94")
    rig.start()
    try:
        rig.send("/permissions")
        _on_menu(rig, "Tool permissions")
        # Traverse the actual tool registry and its nonselectable section
        # header instead of assuming the menu fits on the terminal screen.
        count = re.findall(rb"(\d+) tools", rig.output)
        assert count, rig.output.decode(errors="replace")[-800:]
        _key(rig, "\x1b[B" * int(count[-1]))
        time.sleep(0.3)
        _key(rig, "\r")
        _on_menu(rig, "This CLI process")
        _key(rig, "\x1b[B\r")  # session -> process
        time.sleep(0.4)
        _key(rig, "\x1b")  # back out of top-level permissions menu
        time.sleep(0.25)
        rig.send("read allowed94.txt")
        rig.until(lambda: b"PERMISSIONS_GRANTED_94" in rig.output, timeout=18)
        messages = [m for m in rig.requests[-1]["messages"] if m.get("role") == "tool"]
        assert messages and "PERMITTED_CONTENT_94" in messages[0]["content"]
        assert "permission denied" not in messages[0]["content"].lower()
        # Persistent `read:deny` is intentionally unchanged. The process
        # override must take precedence in the running CLI process.
        assert _config(rig)["tool_permissions"]["read"] == "deny"
    finally:
        rig.close()


def test_ctrl_c_interrupt_does_not_leak_duplicate_notice_into_next_turn(tmp_path):
    stalled = threading.Event()
    release = threading.Event()

    def responder(payload):
        if "NEXT_TURN_94" in json.dumps(payload):
            return "AFTER_INTERRUPT_94", []
        stalled.set()
        release.wait(timeout=12)
        return "SHOULD_NOT_REACH_SCREEN_94", []

    rig = TerminalRig(tmp_path, responder).start()
    try:
        rig.send("start long operation")
        rig.until(stalled.is_set, timeout=13)
        _key(rig=rig, text="NEXT_TURN_94")
        _key(rig=rig, text="\x03")
        release.set()
        rig.until(lambda: b"Interrupted" in rig.output or b"Stopped" in rig.output, timeout=14)
        assert b"agent.interrupted" not in rig.output
        _key(rig=rig, text="\r")
        rig.until(lambda: b"AFTER_INTERRUPT_94" in rig.output, timeout=16)
        assert b"agent.interrupted" not in rig.output
    finally:
        release.set()
        rig.close()


def test_real_permissions_menu_bulk_override_replaces_session_specific_grant(tmp_path):
    """Exercise the user's exact ordering, without injecting permission internals."""

    def responder(payload):
        if any(m.get("role") == "tool" for m in payload["messages"]):
            return "OVERRIDDEN_SCOPE_94", []
        return "", [("read", {"path": "from94.txt"})]

    rig = TerminalRig(tmp_path, responder)
    (rig.work / "from94.txt").write_text("SESSION_TO_PROCESS_94")
    rig.start()
    try:
        rig.send("/permissions")
        _on_menu(rig, "Tool permissions")
        # The fixture registry sorts its tools alphabetically: `read` is #12.
        _key(rig, "\x1b[B" * 11 + "\r")
        rig.until(lambda: b"Settings: read" in rig.output, timeout=10)
        _key(rig, "\r")  # Allow for session.
        # Verify the actual menu shows the session scope before overriding it.
        rig.until(lambda: b"read" in rig.output and b"session" in rig.output, timeout=8)
        time.sleep(0.3)
        count = re.findall(rb"(\d+) tools", rig.output)
        assert count
        _key(rig, "\x1b[B" * int(count[-1]) + "\r")  # Allow all tools.
        rig.until(lambda: b"This CLI process" in rig.output, timeout=12)
        _key(rig, "\x1b[B\r")
        time.sleep(0.35)
        _key(rig, "\x1b")
        time.sleep(0.35)
        rig.send("read the file")
        rig.until(lambda: b"OVERRIDDEN_SCOPE_94" in rig.output, timeout=17)
        tool_messages = [m for m in rig.requests[-1]["messages"] if m.get("role") == "tool"]
        assert tool_messages and "SESSION_TO_PROCESS_94" in tool_messages[0]["content"]
    finally:
        rig.close()
