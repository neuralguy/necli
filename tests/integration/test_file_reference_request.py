import sys

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.slow
def test_interactive_file_references_reach_provider_request(tmp_path):
    """Send Unicode, quoted, absolute, and all-prefixed files through the real terminal"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("FILES_RECEIVED", []))
    files = {
        "заметки.txt": "UNICODE_FILE_CONTENT",
        "my notes.txt": "SPACED_FILE_CONTENT",
        "absolute.txt": "ABSOLUTE_FILE_CONTENT",
        "all_notes.txt": "PREFIXED_FILE_CONTENT",
    }

    for name, content in files.items():
        (rig.work / name).write_text(data=content, encoding="utf-8")

    outside = tmp_path / "private.txt"
    outside.write_text(data="PRIVATE_FILE_CONTENT", encoding="utf-8")
    absolute = rig.work / "absolute.txt"
    message = (
        f'Read @заметки.txt @"my notes.txt" @"{absolute}" '
        f'@all_notes.txt @missing.txt @"{outside}" please'
    )
    rig.start()

    try:
        rig.send(text=message)
        rig.until(predicate=lambda: len(rig.requests) == 1, timeout=20)
        user_messages = [item for item in rig.requests[0]["messages"] if item["role"] == "user"]
        assert len(user_messages) == 1
        expected_blocks = [
            "--- @заметки.txt ---\nUNICODE_FILE_CONTENT\n--- end @заметки.txt ---",
            "--- @my notes.txt ---\nSPACED_FILE_CONTENT\n--- end @my notes.txt ---",
            f"--- @{absolute} ---\nABSOLUTE_FILE_CONTENT\n--- end @{absolute} ---",
            "--- @all_notes.txt ---\nPREFIXED_FILE_CONTENT\n--- end @all_notes.txt ---",
        ]
        assert user_messages[0]["content"] == "\n\n".join([*expected_blocks, message])
    finally:
        rig.close()
