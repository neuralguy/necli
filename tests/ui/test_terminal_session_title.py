import os
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.ui import terminal_title


@pytest.mark.parametrize("status", ["idle", "working", "poll", "done"])
@pytest.mark.parametrize("title", ["Discussion", ""])
def test_session_title_writes_activity_and_conversation_to_terminal(
    monkeypatch, tmp_path, bound_ui_settings, status, title
):
    """Check session title updates through a real terminal output stream"""
    monkeypatch.chdir(path=tmp_path)
    monkeypatch.setenv(name="TERM", value="xterm")
    monkeypatch.setattr(
        target=terminal_title.set_activity_status, name="current_status", value="idle"
    )
    localization = SimpleNamespace(t=lambda *, key: "New chat")
    session = SimpleNamespace(title=title)
    master, slave = os.openpty()

    try:
        with os.fdopen(fd=slave, mode="w", encoding="utf-8") as output:
            monkeypatch.setattr(target=terminal_title.sys, name="__stdout__", value=output)
            terminal_title.set_session_terminal_title(
                session=session,
                status=status,
                localization=localization,
                diagnostics=SimpleNamespace(record=lambda **kwargs: None),
            )
            conversation = title or "New chat"
            expected = f"{tmp_path.name} — {conversation}"

            if status != "idle":
                icon = bound_ui_settings.get(key=f"activity_icons.{status}")
                expected = f"{icon} {expected}"

            assert os.read(master, 4096).decode(encoding="utf-8") == (
                f"\x1b]2;{expected}\x07"
            )
            assert terminal_title.set_activity_status.current_status == status
    finally:
        os.close(master)


def test_session_title_uses_stored_idle_state_without_prefix(
    monkeypatch, tmp_path, bound_ui_settings
):
    """Check implicit idle activity does not prefix the session title"""
    monkeypatch.chdir(path=tmp_path)
    monkeypatch.setattr(
        target=terminal_title.set_activity_status, name="current_status", value="idle"
    )

    assert terminal_title.session_title(
        session=SimpleNamespace(title="Discussion"),
        localization=SimpleNamespace(t=lambda **kwargs: "New chat"),
    ) == f"{tmp_path.name} — Discussion"
