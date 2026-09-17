"""Write text to the system clipboard through available native tools

Functions:
    _real_env - Returns the environment used for clipboard subprocesses
    copy_to_clipboard - Copies text with the first available platform clipboard tool
"""

import contextlib
import os
import shutil
import subprocess

from config.logger import logger


def _real_env() -> dict:
    """Return the environment used for clipboard subprocesses"""
    return os.environ.copy()


def copy_to_clipboard(text: str) -> str | None:
    """Copy text with the first available platform clipboard tool"""

    if not text:
        return "empty text"

    env = _real_env()
    data = text.encode("utf-8")

    candidates: list[tuple[str, list[str], bool]] = []

    if shutil.which("wl-copy"):
        candidates.append(("wl-copy", ["wl-copy"], False))

    if shutil.which("xclip"):
        candidates.append(("xclip", ["xclip", "-selection", "clipboard"], True))

    if shutil.which("xsel"):
        candidates.append(("xsel", ["xsel", "--clipboard", "--input"], True))

    if shutil.which("pbcopy"):
        candidates.append(("pbcopy", ["pbcopy"], False))

    if shutil.which("clip.exe"):
        candidates.append(("clip.exe", ["clip.exe"], False))

    last_err = "no clipboard tool found (wl-copy/xclip/xsel/pbcopy/clip.exe)"

    for name, cmd, detach in candidates:
        try:
            if detach:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )

                try:
                    if proc.stdin is None:
                        raise OSError("clipboard process stdin is unavailable")

                    proc.stdin.write(data)
                    proc.stdin.close()
                except OSError as e:
                    last_err = f"{name}: write failed: {e}"
                    logger.warning(f"clipboard.copy failed via {name}: {e}")

                    with contextlib.suppress(OSError):
                        if proc.stdin is not None:
                            proc.stdin.close()

                    with contextlib.suppress(OSError):
                        proc.terminate()

                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        proc.wait(timeout=1)

                    if proc.poll() is None:
                        with contextlib.suppress(OSError):
                            proc.kill()

                    continue

                logger.info(
                    f"clipboard.copy: {name} ok detached ({len(data)} bytes)"
                )
                return None

            r = subprocess.run(
                cmd, input=data, env=env, capture_output=True, timeout=5
            )

            if r.returncode == 0:
                logger.info(f"clipboard.copy: {name} ok ({len(data)} bytes)")
                return None

            stderr = r.stderr.decode("utf-8", "replace").strip()[:200]
            last_err = f"{name} exit {r.returncode}: {stderr}"
        except (OSError, subprocess.SubprocessError) as e:
            last_err = f"{name}: {e}"
            logger.warning(f"clipboard.copy failed via {name}: {e}")

    return last_err
