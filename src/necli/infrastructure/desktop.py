from __future__ import annotations

import ctypes
import io
import time
from ctypes import POINTER, byref, c_char_p, c_int, c_uint, c_ulong, c_void_p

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
    """Capture and control a desktop through the X11 backend"""

    def __init__(self) -> None:
        """Prepare an adapter without opening a display"""
        self._controller = None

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
                    reference = original_image.resize(
                        (marked_image.width, marked_image.height), Image.LANCZOS
                    )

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

    def _controller_instance(self) -> XTestController:
        """Acquire the XTEST controller on the first input operation"""
        if self._controller is None:
            self._controller = XTestController()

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
            shift_keycode = self._x11.XKeysymToKeycode(
                self._display, self._x11.XStringToKeysym(b"Shift_L")
            )
            self._xtst.XTestFakeKeyEvent(self._display, shift_keycode, 1, 0)

        self._xtst.XTestFakeKeyEvent(self._display, keycode, 1, 0)
        self._xtst.XTestFakeKeyEvent(self._display, keycode, 0, 0)

        if shift:
            self._xtst.XTestFakeKeyEvent(self._display, shift_keycode, 0, 0)

        self._flush()

    def _keysym_for_char(self, *, ch: str) -> int:
        """Return the keysym for one character or zero when none exists"""
        keysym = self._x11.XStringToKeysym(ch.encode())

        if keysym != 0:
            return keysym

        if ord(ch) >= 0x100:
            return 0x01000000 | ord(ch)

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
        """Type one keysym through a temporarily remapped keycode"""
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
        self._xtst.XTestFakeKeyEvent(self._display, keycode, 0, 0)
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
