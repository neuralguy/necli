from __future__ import annotations

import os
import signal
import subprocess
import sys


def shell_utf8_env(*, env: dict[str, str]) -> dict[str, str]:
    """Configure Python subprocesses for UTF-8 on Windows"""
    result = dict(env)

    if sys.platform == "win32":
        result["PYTHONUTF8"] = "1"
        result["PYTHONIOENCODING"] = "utf-8"

    return result


def shell_process_args(*, command: str) -> tuple[str | list[str], bool]:
    """Select a UTF-8 PowerShell command on Windows and preserve POSIX shell use"""
    if sys.platform != "win32":
        return command, True

    encoding_setup = (
        "$null = & chcp.com 65001; "
        "$utf8 = [System.Text.UTF8Encoding]::new(); "
        "[Console]::InputEncoding = $utf8; "
        "[Console]::OutputEncoding = $utf8; "
        "$OutputEncoding = $utf8; "
    )
    script = encoding_setup + command + "\nif (-not $?) { exit 1 }"
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script], False


def terminate_process_tree(*, process: subprocess.Popen, force: bool = False) -> None:
    """Terminate an owned process tree and report failures"""
    if sys.platform != "win32":
        try:
            signum = signal.SIGTERM

            if force:
                signum = signal.SIGKILL

            os.killpg(process.pid, signum)
        except ProcessLookupError:
            pass

        return

    try:
        result = subprocess.run(
            args=["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is not None:
            return

        raise

    if result.returncode != 0 and process.poll() is None:
        raise subprocess.CalledProcessError(
            returncode=result.returncode, cmd=result.args, output=result.stdout, stderr=result.stderr
        )
