import ctypes
import shutil
import sys
from pathlib import Path

try:
    from PIL import ImageGrab
except ImportError:
    ImageGrab = None


def read_windows_clipboard_text() -> str:
    """Read Unicode text from the Windows clipboard using the native API."""
    if sys.platform != "win32":
        return ""

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.restype = ctypes.c_int
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return ""
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return ""
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except (AttributeError, OSError, ValueError):
        return ""


def read_pillow_clipboard_image(dest: Path) -> Path | None:
    """Save a clipboard image using Pillow, or report an unsupported clipboard."""
    if ImageGrab is None:
        return None

    try:
        image = ImageGrab.grabclipboard()
        if image is None:
            return None
        if isinstance(image, list):
            for source in image:
                if str(source).lower().endswith((".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")):
                    shutil.copy2(source, dest)
                    return dest
            return None
        image.save(str(dest), "PNG")
        if dest.stat().st_size > 100:
            return dest
        dest.unlink(missing_ok=True)
        return None
    except (OSError, ValueError, NotImplementedError):
        dest.unlink(missing_ok=True)
        return None
