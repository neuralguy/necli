import shutil
from pathlib import Path

try:
    from PIL import ImageGrab
except ImportError:
    ImageGrab = None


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
