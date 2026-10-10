import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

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


def grab_image_from_clipboard(
    *, dest_dir: Path, pillow_reader: Callable[[Path], Path | None] | None = None
) -> Path | None:
    """Save the current clipboard image and return its path when available"""

    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Convert wall-clock seconds to milliseconds for collision-resistant image filenames
    ts = int(time.time() * 1000)
    dest = target_dir / f"clip_{ts}.png"

    if _has_cmd(cmd="xclip"):
        result = _grab_xclip(dest=dest)

        if result:
            return result

    if _has_cmd(cmd="wl-paste"):
        result = _grab_wl_paste(dest=dest)

        if result:
            return result

    if _has_cmd(cmd="pngpaste"):
        result = _grab_pngpaste(dest=dest)

        if result:
            return result

    if pillow_reader is not None:
        result = pillow_reader(dest)
        if result:
            return result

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
    except (OSError, subprocess.SubprocessError):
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
    except (OSError, subprocess.SubprocessError):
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
    except (OSError, subprocess.SubprocessError):
        dest.unlink(missing_ok=True)
        return None


def cleanup_old_images(*, directory: Path, max_age_hours: int = 24) -> None:
    """Remove expired images from the supplied clipboard image directory"""
    cutoff = time.time() - max_age_hours * 60 * 60  # Maximum image age in seconds

    try:
        for f in directory.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        return
