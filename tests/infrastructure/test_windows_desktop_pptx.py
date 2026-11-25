import ctypes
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


def test_font_candidates_cover_windows_styles(monkeypatch, request, tmp_path):
    """Resolve real Windows font filenames for each supported style"""
    font_dir = tmp_path / "Fonts"
    loader = Mock()
    monkeypatch.setenv("WINDIR", str(tmp_path))
    monkeypatch.setattr(render.shutil, "which", lambda *, cmd: None)
    monkeypatch.setattr(render.ImageFont, "truetype", loader)
    render._font.cache_clear()
    request.addfinalizer(render._font.cache_clear)

    for family, bold, italic, filename in (
        ("arial", False, False, "arial.ttf"),
        ("arial", True, False, "arialbd.ttf"),
        ("arial", False, True, "ariali.ttf"),
        ("arial", True, True, "arialbi.ttf"),
        ("consolas", False, False, "consolas.ttf"),
        ("consolas", True, False, "consolab.ttf"),
        ("consolas", False, True, "consolai.ttf"),
        ("consolas", True, True, "consolabi.ttf"),
    ):
        loader.reset_mock()
        expected = str(font_dir / filename)
        loaded = object()

        def load(*, font, size):
            """Simulate a system with only the selected face installed"""
            if font == expected:
                return loaded

            raise OSError(font)

        loader.side_effect = load
        assert render._font(size=12, family=family, bold=bold, italic=italic) is loaded
        loader.assert_called_with(font=expected, size=12)


def test_font_discovery_preserves_existing_linux_regular_font(monkeypatch, request):
    """Retain the existing DejaVu regular font discovery path"""
    expected = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    loaded = object()

    def load(*, font, size):
        """Simulate a system with only a fallback font installed"""
        if font == expected:
            return loaded

        raise OSError(font)

    monkeypatch.setattr(render.shutil, "which", lambda *, cmd: None)
    monkeypatch.setenv("WINDIR", "/missing")
    loader = Mock(side_effect=load)
    monkeypatch.setattr(render.ImageFont, "truetype", loader)
    render._font.cache_clear()
    request.addfinalizer(render._font.cache_clear)
    assert render._font(size=12, family="DejaVu Sans") is loaded
    loader.assert_called_with(font=expected, size=12)
