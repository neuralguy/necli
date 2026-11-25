from ctypes import c_ulong
from unittest.mock import Mock, call

import pytest

from necli.infrastructure.desktop import DesktopAdapter, XTestController


@pytest.mark.parametrize(
    ("text", "keysym", "keycode"),
    [(" ", 0x20, 65), (",", 0x2C, 59), ("é", 0xE9, 26)],
)
def test_x11_types_latin1_characters_with_their_native_keycodes(text, keysym, keycode):
    """Send both key events for printable characters already mapped by the server"""
    adapter = DesktopAdapter()
    controller = XTestController.__new__(XTestController)
    adapter._controller = controller
    controller._display = 1
    controller._x11 = Mock()
    controller._x11.XKeysymToKeycode.return_value = keycode
    controller._xtst = Mock()

    def get_mapping(display, keycode, count, width):
        """Return the single keysym mapped to the requested keycode"""
        width._obj.value = 1
        return (c_ulong * 1)(keysym)

    controller._x11.XGetKeyboardMapping.side_effect = get_mapping

    adapter.type_text(text=text)

    controller._x11.XKeysymToKeycode.assert_called_once_with(1, keysym)
    assert controller._xtst.XTestFakeKeyEvent.call_args_list == [call(1, keycode, 1, 0), call(1, keycode, 0, 0)]


def test_x11_preserves_the_unicode_mapping_until_the_key_is_released():
    """Keep the new keysym available during keypress delivery and restore the old mapping"""
    adapter = DesktopAdapter()
    controller = XTestController.__new__(XTestController)
    adapter._controller = controller
    controller._display = 1
    controller._free_keycode = 248
    native = Mock()
    controller._x11 = native.x11
    controller._xtst = native.xtst
    controller._x11.XKeysymToKeycode.return_value = 0
    controller._x11.XGetKeyboardMapping.return_value = (c_ulong * 1)()
    events = []

    def change_mapping(display, keycode, width, symbols, count):
        """Record the server mapping at the time it changes"""
        events.append(("mapping", keycode, symbols[0]))

    def send_key(display, keycode, pressed, delay):
        """Require a delayed release so the client can read the temporary mapping"""
        if not pressed:
            assert delay > 0

        events.append(("key", keycode, pressed))

    controller._x11.XChangeKeyboardMapping.side_effect = change_mapping
    controller._xtst.XTestFakeKeyEvent.side_effect = send_key

    adapter.type_text(text="П")

    assert events == [("mapping", 248, 0x0100041F), ("key", 248, 1), ("key", 248, 0), ("mapping", 248, 0)]
