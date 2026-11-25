import ctypes
from pathlib import Path
from unittest.mock import Mock

from necli.infrastructure import desktop
from necli.infrastructure.documents.pptx import render


class FakeUser32:
    """Record native input without changing the desktop"""

    def __init__(self):
        """Initialize the native event recorder"""
        self.events = []
        self.SendInput = self._send_input
        self.SetCursorPos = self._set_cursor_pos

    def _send_input(self, count, pointer, size):
        """Record a native event with its declared record size"""
        event = ctypes.cast(pointer, ctypes.POINTER(desktop._Input)).contents

        if event.type == desktop.WindowsController._INPUT_KEYBOARD:
            flags = event.ki.dwFlags
        else:
            flags = event.mi.dwFlags

        self.events.append((event.type, event.ki.wVk, event.ki.wScan, flags, size))
        return count

    def _set_cursor_pos(self, x, y):
        """Record the requested screen coordinates"""
        self.position = (x, y)
        return 1


def windows_controller():
    """Create a Windows controller around a mocked native boundary"""
    controller = desktop.WindowsController.__new__(desktop.WindowsController)
    controller._user32 = FakeUser32()
    return controller


def test_windows_adapter_selects_native_backend_without_loading_x11(monkeypatch):
    """Select native Windows input without loading X11"""
    monkeypatch.setattr(desktop.os, "name", "nt")
    adapter = desktop.DesktopAdapter()
    assert adapter._backend_type is desktop.WindowsController


def test_windows_click_and_key_combination_release_inputs():
    """Emit paired mouse and modifier input packets"""
    controller = windows_controller()
    controller.click(x=31, y=47, button=1)
    controller.press_keys(tokens=["ctrl", "shift", "a"])
    assert controller._user32.position == (31, 47)
    assert [event[3] for event in controller._user32.events[:2]] == [2, 4]
    assert [event[1] for event in controller._user32.events[2:]] == [0x11, 0x10, ord("A"), ord("A"), 0x10, 0x11]
    assert [event[3] for event in controller._user32.events[2:]] == [0, 0, 0, 2, 2, 2]
    assert all(event[4] == ctypes.sizeof(desktop._Input) for event in controller._user32.events)


def test_windows_unicode_text_sends_utf16_packets():
    """Preserve Cyrillic and non-BMP text through paired UTF-16 packets"""
    controller = windows_controller()
    text = "Привет\U0001f600"
    controller.type_text(text=text)
    encoded = text.encode(encoding="utf-16-le")
    units = [int.from_bytes(encoded[index:index + 2], byteorder="little") for index in range(0, len(encoded), 2)]
    events = controller._user32.events
    assert [event[2] for event in events[::2]] == units
    assert [event[2] for event in events[1::2]] == units
    assert [event[3] for event in events[::2]] == [4] * len(units)
    assert [event[3] for event in events[1::2]] == [6] * len(units)


def test_win32_input_structure_uses_pointer_width_for_extra_info():
    """Match Windows INPUT layout on the host pointer width"""
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(desktop._Input) == 40
        assert ctypes.sizeof(desktop._MouseInput) == 32
    else:
        assert ctypes.sizeof(desktop._Input) == 28
        assert ctypes.sizeof(desktop._MouseInput) == 24


def test_font_candidates_cover_windows_styles(monkeypatch, tmp_path):
    """Resolve real Windows font filenames for each supported style"""
    font_dir = tmp_path / "Fonts"
    font_dir.mkdir()

    for filename in ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf", "consola.ttf", "consolab.ttf", "consolai.ttf", "consolabi.ttf"):
        (font_dir / filename).touch()

    loader = Mock()
    monkeypatch.setenv("WINDIR", str(tmp_path))
    monkeypatch.setattr(render.ImageFont, "truetype", loader)

    for bold, italic, mono, filename in (
        (False, False, False, "arial.ttf"),
        (True, False, False, "arialbd.ttf"),
        (False, True, False, "ariali.ttf"),
        (True, True, False, "arialbi.ttf"),
        (False, False, True, "consola.ttf"),
        (True, False, True, "consolab.ttf"),
        (False, True, True, "consolai.ttf"),
        (True, True, True, "consolabi.ttf"),
    ):
        render._font(size=12, bold=bold, italic=italic, mono=mono)
        loader.assert_called_with(font=str(font_dir / filename), size=12)


def test_font_discovery_preserves_existing_linux_regular_font(monkeypatch):
    """Retain the existing DejaVu regular font discovery path"""
    expected = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    monkeypatch.setattr(Path, "is_file", lambda self: self == expected)
    loader = Mock()
    monkeypatch.setattr(render.ImageFont, "truetype", loader)
    render._font(size=12)
    loader.assert_called_once_with(font=str(expected), size=12)
