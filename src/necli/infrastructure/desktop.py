from __future__ import annotations

import ctypes
import io
import os
import time
from ctypes import (
    POINTER,
    Structure,
    Union,
    byref,
    c_char_p,
    c_int,
    c_int32,
    c_size_t,
    c_uint,
    c_uint16,
    c_uint32,
    c_ulong,
    c_void_p,
)
from typing import ClassVar

from PIL import Image, ImageChops, ImageGrab

from necli.core.models.desktop import DesktopOperationError, DesktopScreenshot

_KEY_ALIASES = {
    "alt": "Alt_L",
    "altgr": "ISO_Level3_Shift",
    "backspace": "BackSpace",
    "capslock": "Caps_Lock",
    "control": "Control_L",
    "ctrl": "Control_L",
    "del": "Delete",
    "delete": "Delete",
    "down": "Down",
    "end": "End",
    "enter": "Return",
    "esc": "Escape",
    "home": "Home",
    "ins": "Insert",
    "insert": "Insert",
    "left": "Left",
    "meta": "Super_L",
    "pagedown": "Next",
    "pageup": "Prior",
    "pause": "Pause",
    "pgdn": "Next",
    "pgup": "Prior",
    "print": "Print",
    "printscreen": "Print",
    "return": "Return",
    "right": "Right",
    "shift": "Shift_L",
    "space": "space",
    "super": "Super_L",
    "tab": "Tab",
    "up": "Up",
    "win": "Super_L",
    **{f"f{index}": f"F{index}" for index in range(1, 25)},
}


class DesktopAdapter:
    """Capture and control the desktop using the native platform backend"""

    def __init__(self) -> None:
        """Prepare an adapter without opening a display"""
        self._controller = None

        if os.name == "nt":
            self._backend_type = WindowsController
        else:
            self._backend_type = XTestController

    def capture(self) -> DesktopScreenshot:
        """Capture the desktop as encoded PNG bytes"""
        try:
            image = ImageGrab.grab().convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return DesktopScreenshot(png=buffer.getvalue(), width=image.width, height=image.height)
        except Exception as error:
            raise DesktopOperationError(f"screen capture failed: {error}") from error

    def locate_mark(
        self, *, original: DesktopScreenshot, marked_png: bytes
    ) -> tuple[int, int] | None:
        """Find the marked location in the original screenshot coordinates"""
        with Image.open(io.BytesIO(original.png)) as original_image:
            with Image.open(io.BytesIO(marked_png)) as marked_image:
                original_image = original_image.convert("RGB")
                marked_image = marked_image.convert("RGB")
                reference = original_image

                if (reference.width, reference.height) != (marked_image.width, marked_image.height):
                    reference = original_image.resize((marked_image.width, marked_image.height), Image.LANCZOS)

                red, green, blue = ImageChops.difference(reference, marked_image).split()
                channels = ImageChops.lighter(ImageChops.lighter(red, green), blue)
                mask = channels.point(lambda value: 255 if value > 60 else 0)
                cell = 8
                columns = max(1, mask.width // cell)
                rows = max(1, mask.height // cell)
                cells = mask.resize((columns, rows), Image.BOX)
                cells = cells.point(lambda value: 255 if value > 80 else 0)
                blob = self._largest_blob(mask=cells)

                if blob is None:
                    return None

                count, left, top, right, bottom = blob

                if count > columns * rows * 0.3:
                    return None

                received_x = (left + right + 1) / 2 * mask.width / columns
                received_y = (top + bottom + 1) / 2 * mask.height / rows
                return (
                    round(received_x * original.width / marked_image.width),
                    round(received_y * original.height / marked_image.height),
                )

    def click(self, *, x: int, y: int, button: int) -> None:
        """Click at the specified desktop coordinates"""
        self._controller_instance().click(x=x, y=y, button=button)

    def press_keys(self, *, text: str) -> None:
        """Press the supplied key combination"""
        tokens = [part.strip() for part in text.split("+") if part.strip()]

        if not tokens:
            raise DesktopOperationError("empty key combination")

        controller = self._controller_instance()

        if isinstance(controller, WindowsController):
            controller.press_keys(tokens=tokens)
            return

        keycodes = []

        for token in tokens:
            name = _KEY_ALIASES.get(token.lower(), token)
            keysym = controller._x11.XStringToKeysym(name.encode())

            if keysym == 0:
                raise DesktopOperationError(f"unknown key: {token}")

            keycode = controller._x11.XKeysymToKeycode(controller._display, keysym)

            if keycode == 0:
                raise DesktopOperationError(f"key not mapped: {token}")

            keycodes.append(keycode)

        for keycode in keycodes:
            controller._xtst.XTestFakeKeyEvent(controller._display, keycode, 1, 0)

        for keycode in reversed(keycodes):
            controller._xtst.XTestFakeKeyEvent(controller._display, keycode, 0, 0)

        controller._flush()

    def type_text(self, *, text: str) -> None:
        """Type the supplied text one character at a time"""
        controller = self._controller_instance()

        if isinstance(controller, WindowsController):
            controller.type_text(text=text)
            return

        for character in text:
            if character == "\n":
                self.press_keys(text="enter")
                continue

            if character == "\t":
                self.press_keys(text="tab")
                continue

            controller._press_char(ch=character)
            time.sleep(0.008)

    def close(self) -> None:
        """Close the acquired X11 display connection"""
        if self._controller is not None:
            self._controller.close()
            self._controller = None

    def _controller_instance(self) -> XTestController | WindowsController:
        """Acquire the native controller on the first input operation"""
        if self._controller is None:
            self._controller = self._backend_type()

        return self._controller

    def _largest_blob(self, *, mask: Image.Image) -> tuple[int, int, int, int, int] | None:
        """Return the largest connected white region as cell count and bounding box"""
        width, height = mask.size
        pixels = mask.load()
        visited = bytearray(width * height)
        best = None

        for start_y in range(height):
            for start_x in range(width):
                if pixels[start_x, start_y] == 0 or visited[start_y * width + start_x]:
                    continue

                stack = [(start_x, start_y)]
                visited[start_y * width + start_x] = 1
                left = right = start_x
                top = bottom = start_y
                count = 0

                while stack:
                    x, y = stack.pop()
                    count += 1

                    if x < left:
                        left = x

                    if x > right:
                        right = x

                    if y < top:
                        top = y

                    if y > bottom:
                        bottom = y

                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            next_x = x + dx
                            next_y = y + dy

                            if (
                                0 <= next_x < width
                                and 0 <= next_y < height
                                and pixels[next_x, next_y] > 0
                                and not visited[next_y * width + next_x]
                            ):
                                visited[next_y * width + next_x] = 1
                                stack.append((next_x, next_y))

                if best is None or count > best[0]:
                    best = (count, left, top, right, bottom)

        return best


class _MouseInput(Structure):
    _fields_ = [
        ("dx", c_int32),
        ("dy", c_int32),
        ("mouseData", c_uint32),
        ("dwFlags", c_uint32),
        ("time", c_uint32),
        ("dwExtraInfo", c_size_t),
    ]


class _KeyboardInput(Structure):
    _fields_ = [
        ("wVk", c_uint16),
        ("wScan", c_uint16),
        ("dwFlags", c_uint32),
        ("time", c_uint32),
        ("dwExtraInfo", c_size_t),
    ]


class _HardwareInput(Structure):
    _fields_ = [("uMsg", c_uint32), ("wParamL", c_uint16), ("wParamH", c_uint16)]


class _InputUnion(Union):
    _fields_: ClassVar = [("mi", _MouseInput), ("ki", _KeyboardInput), ("hi", _HardwareInput)]


class _Input(Structure):
    _anonymous_ = ("union",)
    _fields_ = [("type", c_uint32), ("union", _InputUnion)]


class WindowsController:
    """Send native pointer and keyboard input through user32"""

    _KEYS: ClassVar = {
        "alt_l": 0x12, "control_l": 0x11, "shift_l": 0x10, "super_l": 0x5B,
        "backspace": 0x08, "caps_lock": 0x14, "delete": 0x2E, "down": 0x28,
        "end": 0x23, "return": 0x0D, "escape": 0x1B, "home": 0x24,
        "insert": 0x2D, "left": 0x25, "next": 0x22, "prior": 0x21,
        "pause": 0x13, "print": 0x2C, "right": 0x27, "space": 0x20,
        "tab": 0x09, "up": 0x26,
    }
    _BUTTONS: ClassVar = {1: (0x0002, 0x0004), 2: (0x0020, 0x0040), 3: (0x0008, 0x0010)}
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004
    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1

    def __init__(self):
        """Load the Win32 input API with pointer-safe ctypes signatures"""
        try:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        except (AttributeError, OSError) as error:
            raise DesktopOperationError(f"Windows input API unavailable: {error}") from error

        self._user32.SendInput.argtypes = [c_uint32, POINTER(_Input), c_int32]
        self._user32.SendInput.restype = c_uint32
        self._user32.SetCursorPos.argtypes = [c_int32, c_int32]
        self._user32.SetCursorPos.restype = c_int32

    def _send(self, event: _Input) -> None:
        """Submit one correctly sized native input record"""
        if self._user32.SendInput(1, byref(event), ctypes.sizeof(_Input)) != 1:
            raise DesktopOperationError("Windows SendInput failed")

    def click(self, *, x: int, y: int, button: int) -> None:
        """Move the pointer and click a supported mouse button"""
        flags = self._BUTTONS.get(button)

        if flags is None:
            raise DesktopOperationError(f"unsupported mouse button: {button}")

        if not self._user32.SetCursorPos(x, y):
            raise DesktopOperationError("Windows SetCursorPos failed")

        for flag in flags:
            event = _Input(type=self._INPUT_MOUSE)
            event.mi.dwFlags = flag
            self._send(event=event)

    def _key(self, *, key: int, release: bool = False) -> None:
        """Send one virtual-key press or release"""
        event = _Input(type=self._INPUT_KEYBOARD)
        event.ki.wVk = key

        if release:
            event.ki.dwFlags = self._KEYEVENTF_KEYUP

        self._send(event=event)

    def press_keys(self, *, tokens: list[str]) -> None:
        """Press a key combination and release successfully pressed keys"""
        keys = []

        for token in tokens:
            name = _KEY_ALIASES.get(token.lower(), token).lower()
            key = self._KEYS.get(name)

            if key is None and len(name) == 1 and name.isascii() and name.isalnum():
                key = ord(name.upper())

            if key is None and name.startswith("f") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
                key = 0x6F + int(name[1:])

            if key is None:
                raise DesktopOperationError(f"unknown Windows key: {token}")

            keys.append(key)

        pressed = []

        try:
            for key in keys:
                self._key(key=key)
                pressed.append(key)
        finally:
            for key in reversed(pressed):
                self._key(key=key, release=True)

    def type_text(self, *, text: str) -> None:
        """Type Unicode text through paired UTF-16 input packets"""
        for character in text:
            if character == "\n":
                self.press_keys(tokens=["enter"])
            elif character == "\t":
                self.press_keys(tokens=["tab"])
            else:
                encoded = character.encode(encoding="utf-16-le")

                for offset in range(0, len(encoded), 2):
                    for release in (False, True):
                        event = _Input(type=self._INPUT_KEYBOARD)
                        event.ki.wScan = int.from_bytes(encoded[offset:offset + 2], byteorder="little")
                        event.ki.dwFlags = self._KEYEVENTF_UNICODE

                        if release:
                            event.ki.dwFlags |= self._KEYEVENTF_KEYUP

                        self._send(event=event)

                time.sleep(0.008)

    def close(self) -> None:
        """Release native input resources"""


class XTestController:
    """Send fake pointer and keyboard events through the XTEST extension"""

    def __init__(self):
        """Load X11 libraries and open the default display"""
        try:
            self._x11 = ctypes.cdll.LoadLibrary(name="libX11.so.6")
            self._xtst = ctypes.cdll.LoadLibrary(name="libXtst.so.6")
        except OSError as error:
            raise DesktopOperationError(f"X11 libraries unavailable: {error}") from error

        x11 = self._x11
        xtst = self._xtst
        x11.XOpenDisplay.argtypes = [c_char_p]
        x11.XOpenDisplay.restype = c_void_p
        x11.XFlush.argtypes = [c_void_p]
        x11.XFlush.restype = c_int
        x11.XSync.argtypes = [c_void_p, c_uint]
        x11.XSync.restype = c_int
        x11.XDefaultScreen.argtypes = [c_void_p]
        x11.XDefaultScreen.restype = c_int
        x11.XStringToKeysym.argtypes = [c_char_p]
        x11.XStringToKeysym.restype = c_ulong
        x11.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
        x11.XKeysymToKeycode.restype = c_uint
        x11.XDisplayKeycodes.argtypes = [c_void_p, POINTER(c_int), POINTER(c_int)]
        x11.XDisplayKeycodes.restype = c_int
        x11.XGetKeyboardMapping.argtypes = [c_void_p, c_uint, c_int, POINTER(c_int)]
        x11.XGetKeyboardMapping.restype = POINTER(c_ulong)
        x11.XChangeKeyboardMapping.argtypes = [c_void_p, c_int, c_int, POINTER(c_ulong), c_int]
        x11.XChangeKeyboardMapping.restype = c_int
        x11.XFree.argtypes = [c_void_p]
        x11.XFree.restype = c_int
        x11.XCloseDisplay.argtypes = [c_void_p]
        x11.XCloseDisplay.restype = c_int
        xtst.XTestFakeMotionEvent.argtypes = [c_void_p, c_uint, c_int, c_int, c_ulong]
        xtst.XTestFakeMotionEvent.restype = c_int
        xtst.XTestFakeButtonEvent.argtypes = [c_void_p, c_uint, c_uint, c_ulong]
        xtst.XTestFakeButtonEvent.restype = c_int
        xtst.XTestFakeKeyEvent.argtypes = [c_void_p, c_uint, c_uint, c_ulong]
        xtst.XTestFakeKeyEvent.restype = c_int
        self._display = x11.XOpenDisplay(None)

        if not self._display:
            raise DesktopOperationError("cannot open the X display")

        self._screen = x11.XDefaultScreen(self._display)
        self._free_keycode = 0

    def close(self) -> None:
        """Close the X11 display connection"""
        if self._display:
            self._x11.XCloseDisplay(self._display)
            self._display = None

    def click(self, *, x: int, y: int, button: int) -> None:
        """Move the pointer and press one mouse button"""
        display = self._display
        self._xtst.XTestFakeMotionEvent(display, self._screen, x, y, 0)
        self._flush()
        self._xtst.XTestFakeButtonEvent(display, button, 1, 0)
        self._xtst.XTestFakeButtonEvent(display, button, 0, 0)
        self._flush()

    def _flush(self) -> None:
        """Flush the display connection and wait for the server"""
        self._x11.XSync(self._display, 0)

    def _press_char(self, *, ch: str) -> None:
        """Type one character through its mapped keycode"""
        keysym = self._keysym_for_char(ch=ch)

        if keysym == 0:
            raise DesktopOperationError(f"unsupported character: U+{ord(ch):04X}")

        keycode = self._x11.XKeysymToKeycode(self._display, keysym)

        if keycode == 0:
            self._press_remapped(keysym=keysym)
            return

        columns = self._keycode_columns(keycode=keycode)

        if columns and keysym == columns[0]:
            shift = False
        elif len(columns) > 1 and keysym == columns[1]:
            shift = True
        else:
            self._press_remapped(keysym=keysym)
            return

        if shift:
            shift_keycode = self._x11.XKeysymToKeycode(self._display, self._x11.XStringToKeysym(b"Shift_L"))
            self._xtst.XTestFakeKeyEvent(self._display, shift_keycode, 1, 0)

        self._xtst.XTestFakeKeyEvent(self._display, keycode, 1, 0)
        self._xtst.XTestFakeKeyEvent(self._display, keycode, 0, 0)

        if shift:
            self._xtst.XTestFakeKeyEvent(self._display, shift_keycode, 0, 0)

        self._flush()

    def _keysym_for_char(self, *, ch: str) -> int:
        """Use native Latin-1 keysyms and Unicode keysyms for higher codepoints"""
        codepoint = ord(ch)

        if 0x20 <= codepoint <= 0x7E or 0xA0 <= codepoint <= 0xFF:
            return codepoint

        if codepoint >= 0x100:
            return 0x01000000 | codepoint

        return 0

    def _keycode_columns(self, *, keycode: int) -> list[int]:
        """Return the keysyms mapped to one keycode across modifier columns"""
        count = c_int()
        pointer = self._x11.XGetKeyboardMapping(self._display, keycode, 1, byref(count))

        if not pointer:
            return []

        columns = [pointer[index] for index in range(count.value)]
        self._x11.XFree(pointer)
        return columns

    def _press_remapped(self, *, keysym: int) -> None:
        """Keep the temporary mapping available while the focused client reads the keypress"""
        keycode = self._unused_keycode()

        if keycode == 0:
            raise DesktopOperationError("no free keycode to remap")

        columns = self._keycode_columns(keycode=keycode)
        width = max(len(columns), 1)
        patched = (c_ulong * width)()
        patched[0] = keysym
        self._x11.XChangeKeyboardMapping(self._display, keycode, width, patched, 1)
        self._flush()
        self._xtst.XTestFakeKeyEvent(self._display, keycode, 1, 0)
        key_release_delay_ms = 30
        self._xtst.XTestFakeKeyEvent(self._display, keycode, 0, key_release_delay_ms)
        self._flush()
        restored = (c_ulong * width)(*columns)
        self._x11.XChangeKeyboardMapping(self._display, keycode, width, restored, 1)
        self._flush()

    def _unused_keycode(self) -> int:
        """Return a cached keycode whose keysym columns are all unmapped"""
        if self._free_keycode:
            return self._free_keycode

        minimum = c_int()
        maximum = c_int()
        self._x11.XDisplayKeycodes(self._display, byref(minimum), byref(maximum))
        span = maximum.value - minimum.value + 1
        width = c_int()
        pointer = self._x11.XGetKeyboardMapping(self._display, minimum.value, span, byref(width))

        if not pointer:
            return 0

        keycode = 0

        for row in range(span - 1, -1, -1):
            base = row * width.value
            mapped = any(pointer[base + column] for column in range(width.value))

            if not mapped:
                keycode = minimum.value + row
                break

        self._x11.XFree(pointer)
        self._free_keycode = keycode
        return keycode
