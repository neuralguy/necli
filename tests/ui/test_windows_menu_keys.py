from collections import deque
from io import StringIO
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.ui import _keyreader, menu


def _windows_input(*, monkeypatch, data):
    """Provide buffered Windows console characters to the menu reader"""
    characters = deque(data)
    monkeypatch.setattr(_keyreader, "_IS_WIN", True)
    monkeypatch.setattr(
        _keyreader,
        "msvcrt",
        SimpleNamespace(getwch=characters.popleft, kbhit=lambda: bool(characters)),
        raising=False,
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("\xe0H", "up"),
        ("\xe0P", "down"),
        ("\xe0G", "home"),
        ("\xe0O", "end"),
        ("\xe0I", "page-up"),
        ("\xe0Q", "page-down"),
        ("\x00M", "right"),
        ("\x00K", "left"),
        ("\x1b[A", "up"),
        ("\x1b[B", "down"),
        ("\x1b[C", "right"),
        ("\x1b[D", "left"),
        ("\x1b[H", "home"),
        ("\x1b[F", "end"),
        ("\x1bOA", "up"),
        ("\x1bOB", "down"),
        ("\x1b", "escape"),
        ("\r", "enter"),
    ],
)
def test_windows_navigation_formats(monkeypatch, data, expected):
    """Normalize native console and ANSI arrow keys without splitting sequences"""
    _windows_input(monkeypatch=monkeypatch, data=data)
    assert _keyreader.drain_keys() == expected


def test_first_launch_menu_moves_with_windows_ansi_arrow(monkeypatch, bound_ui_settings):
    """Exercise direct onboarding selection with an ANSI Windows arrow"""
    _windows_input(monkeypatch=monkeypatch, data="\x1b[B")
    monkeypatch.setattr(menu.sys, "stdout", StringIO())
    monkeypatch.setattr(menu, "t", lambda **kwargs: "#ffffff")
    original_drain = _keyreader.drain_keys

    def read_then_confirm():
        """Confirm the selection only after the buffered arrow has been handled"""
        key = original_drain()

        if key == "down":
            _windows_input(monkeypatch=monkeypatch, data="\r")

        return key

    monkeypatch.setattr(menu, "_drain_keys", read_then_confirm)
    assert menu.select_menu(items=[{"label": "First"}, {"label": "Second"}]) == 1
