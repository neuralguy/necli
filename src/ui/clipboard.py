"""Read clipboard images through the native tools available on each platform

Constants:
    _IMAGES_DIR - Stores clipboard images when no session-specific directory is supplied

Objects:
    _ORIGINAL_DISPLAY - Preserves the process display selected before runtime display changes
    _ORIGINAL_WAYLAND_DISPLAY - Preserves the process Wayland display selected before runtime display changes

Functions:
    _has_cmd - Reports whether an external clipboard command is available
    _get_real_clipboard_env - Builds an environment targeting the original desktop display
    grab_image_from_clipboard - Saves the current clipboard image and returns its path when available
    _grab_xclip - Reads an X11 clipboard image through xclip
    _grab_wl_paste - Reads a Wayland clipboard image through wl-paste
    _grab_pngpaste - Reads a macOS clipboard image through pngpaste
    _grab_pillow - Reads a clipboard image through Pillow ImageGrab
    cleanup_old_images - Removes expired images from the shared clipboard image directory
"""

import os
import shutil
import subprocess
import time
from pathlib import Path

from PIL import ImageGrab

import config
from config.logger import logger

_IMAGES_DIR = config.BASE_DIR / "clipboard_images"
_IMAGES_DIR.mkdir(parents=True, exist_ok=True)

_ORIGINAL_DISPLAY: str | None = os.environ.get("DISPLAY")
_ORIGINAL_WAYLAND_DISPLAY: str | None = os.environ.get("WAYLAND_DISPLAY")


def _has_cmd(cmd: str) -> bool:
    """Report whether an external clipboard command is available"""
    return shutil.which(cmd) is not None


def _get_real_clipboard_env() -> dict:
    """Build an environment targeting the original desktop display"""
    env = os.environ.copy()

    if _ORIGINAL_DISPLAY is not None:
        env["DISPLAY"] = _ORIGINAL_DISPLAY
    elif "DISPLAY" in env and env["DISPLAY"] == ":99":
        env["DISPLAY"] = ":0"

    if _ORIGINAL_WAYLAND_DISPLAY is not None:
        env["WAYLAND_DISPLAY"] = _ORIGINAL_WAYLAND_DISPLAY

    return env


def grab_image_from_clipboard(dest_dir: Path | None = None) -> Path | None:
    """Save the current clipboard image and return its path when available"""

    if dest_dir is not None:
        target_dir = Path(dest_dir)
    else:
        target_dir = _IMAGES_DIR

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(f"clipboard.grab: cannot create dir {target_dir}: {e}")
        target_dir = _IMAGES_DIR

    # Convert wall-clock seconds to milliseconds for collision-resistant image filenames
    ts = int(time.time() * 1000)
    dest = target_dir / f"clip_{ts}.png"
    logger.debug("clipboard.grab: trying tools (xclip/wl-paste/pngpaste/pillow)")

    if _has_cmd(cmd="xclip"):
        result = _grab_xclip(dest=dest)

        if result:
            logger.info(f"clipboard.grab: xclip ok → {result} ({result.stat().st_size} bytes)")
            return result

    if _has_cmd(cmd="wl-paste"):
        result = _grab_wl_paste(dest=dest)

        if result:
            logger.info(f"clipboard.grab: wl-paste ok → {result}")
            return result

    if _has_cmd(cmd="pngpaste"):
        result = _grab_pngpaste(dest=dest)

        if result:
            logger.info(f"clipboard.grab: pngpaste ok → {result}")
            return result

    result = _grab_pillow(dest=dest)

    if result:
        logger.info(f"clipboard.grab: pillow ok → {result}")
        return result

    logger.debug("clipboard.grab: no image in clipboard")
    return None


def _grab_xclip(dest: Path) -> Path | None:
    """Read an X11 clipboard image through xclip"""

    try:
        env = _get_real_clipboard_env()

        check = subprocess.run(
            ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
            capture_output=True,
            text=True,
            timeout=3,
            env=env,
        )
        targets = check.stdout.lower()

        mime = None

        if "image/png" in targets:
            mime = "image/png"
        elif "image/jpeg" in targets:
            mime = "image/jpeg"
        elif "image/bmp" in targets:
            mime = "image/bmp"

        if not mime:
            return None

        result = subprocess.run(
            ["xclip", "-selection", "clipboard", "-t", mime, "-o"],
            capture_output=True,
            timeout=5,
            env=env,
        )

        if result.returncode != 0 or not result.stdout:
            return None

        dest.write_bytes(result.stdout)

        if dest.stat().st_size < 100:
            dest.unlink(missing_ok=True)
            return None

        return dest
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug(f"clipboard.grab: xclip failed: {e}", exc_info=True)
        dest.unlink(missing_ok=True)
        return None


def _grab_wl_paste(dest: Path) -> Path | None:
    """Read a Wayland clipboard image through wl-paste"""

    try:
        env = _get_real_clipboard_env()

        check = subprocess.run(
            ["wl-paste", "--list-types"],
            capture_output=True,
            text=True,
            timeout=3,
            env=env,
        )
        types = check.stdout.lower()

        mime = None

        if "image/png" in types:
            mime = "image/png"
        elif "image/jpeg" in types:
            mime = "image/jpeg"

        if not mime:
            return None

        result = subprocess.run(
            ["wl-paste", "--type", mime],
            capture_output=True,
            timeout=5,
            env=env,
        )

        if result.returncode != 0 or not result.stdout:
            return None

        dest.write_bytes(result.stdout)

        if dest.stat().st_size < 100:
            dest.unlink(missing_ok=True)
            return None

        return dest
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug(f"clipboard.grab: wl-paste failed: {e}", exc_info=True)
        dest.unlink(missing_ok=True)
        return None


def _grab_pngpaste(dest: Path) -> Path | None:
    """Read a macOS clipboard image through pngpaste"""

    try:
        result = subprocess.run(
            ["pngpaste", str(dest)],
            capture_output=True,
            timeout=5,
        )

        if result.returncode != 0:
            dest.unlink(missing_ok=True)
            return None

        if dest.exists() and dest.stat().st_size > 100:
            return dest

        dest.unlink(missing_ok=True)
        return None
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug(f"clipboard.grab: pngpaste failed: {e}", exc_info=True)
        dest.unlink(missing_ok=True)
        return None


def _grab_pillow(dest: Path) -> Path | None:
    """Read a clipboard image through Pillow ImageGrab"""

    try:
        img = ImageGrab.grabclipboard()

        if img is None:
            return None

        if isinstance(img, list):
            for f in img:
                if f.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
                ):
                    shutil.copy2(f, dest)
                    return dest

            return None

        img.save(str(dest), "PNG")

        if dest.stat().st_size > 100:
            return dest

        dest.unlink(missing_ok=True)
        return None
    except (OSError, ValueError) as e:
        logger.debug(f"clipboard.grab: Pillow ImageGrab failed: {e}", exc_info=True)
        dest.unlink(missing_ok=True)
        return None


def cleanup_old_images(max_age_hours: int = 24) -> None:
    """Remove expired images from the shared clipboard image directory"""
    cutoff = time.time() - max_age_hours * 60 * 60  # Maximum image age in seconds

    try:
        for f in _IMAGES_DIR.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError as e:
        logger.debug(f"clipboard cleanup failed: {e}", exc_info=True)
