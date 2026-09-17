"""Send gated desktop notifications for completed agent turns

Constants:
    _APP_NAME - Supplies the application label shown by desktop notification systems

Objects:
    _last_notify_monotonic - Stores the monotonic timestamp of the most recent scheduled notification
    _ORIGINAL_DISPLAY - Preserves the process display selected before runtime display changes
    _ORIGINAL_WAYLAND_DISPLAY - Preserves the process Wayland display selected before runtime display changes

Functions:
    _desktop_env - Builds an environment targeting the original desktop display
    _windows_toast_command - Builds the PowerShell command used for a Windows toast
    send_desktop_notification - Sends one desktop notification through the active platform backend
    _send_in_thread - Dispatches one desktop notification on a daemon thread
    notifications_enabled - Reads whether desktop notifications are enabled
    _passes_gates - Applies notification duration, focus, and duplicate-suppression gates
    notify_turn_finished - Schedules a completion notification when the turn passes all gates
    notify_test - Sends the settings test notification without completion gates
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
import threading
import time

from config.i18n import format_duration, t
from config.logger import logger
from config.settings import get as config_get
from tools.runtime.background import has_running_work
from ui.focus import is_terminal_focused

_APP_NAME = "AI Agent"

_last_notify_monotonic = 0.0

_ORIGINAL_DISPLAY: str | None = os.environ.get("DISPLAY")
_ORIGINAL_WAYLAND_DISPLAY: str | None = os.environ.get("WAYLAND_DISPLAY")


def _desktop_env() -> dict:
    """Build an environment targeting the original desktop display"""
    env = os.environ.copy()

    if _ORIGINAL_DISPLAY is not None:
        env["DISPLAY"] = _ORIGINAL_DISPLAY
    elif env.get("DISPLAY") == ":99":
        env["DISPLAY"] = ":0"

    if _ORIGINAL_WAYLAND_DISPLAY is not None:
        env["WAYLAND_DISPLAY"] = _ORIGINAL_WAYLAND_DISPLAY

    return env


def _windows_toast_command(title: str, body: str) -> list[str]:
    """Build the PowerShell command used for a Windows toast"""
    safe_title = html.escape(title, quote=False)
    safe_body = html.escape(body, quote=False)
    xml = (
        "<toast><visual><binding template='ToastGeneric'>"
        f"<text>{safe_title}</text><text>{safe_body}</text>"
        "</binding></visual></toast>"
    )
    escaped = xml.replace("'", "''")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications,"
        " ContentType = WindowsRuntime] | Out-Null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument,"
        " ContentType = WindowsRuntime] | Out-Null;"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml('{escaped}');"
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml;"
        "$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)"
        ".Show($toast)"
    )
    return [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        script,
    ]


def send_desktop_notification(title: str, body: str) -> bool:
    """Send one desktop notification through the active platform backend"""

    try:
        if sys.platform == "win32":
            result = subprocess.run(
                _windows_toast_command(title=title, body=body),
                capture_output=True,
                timeout=10,
                check=False,
            )
            return result.returncode == 0

        if sys.platform == "darwin":
            if shutil.which("osascript") is None:
                return False

            quoted = body.replace("\\", "\\\\").replace('"', '\\"')
            titled = title.replace("\\", "\\\\").replace('"', '\\"')
            result = subprocess.run(
                [
                    "osascript",
                    "-e",
                    f'display notification "{quoted}" with title "{titled}"',
                ],
                capture_output=True,
                timeout=5,
                check=False,
            )
            return result.returncode == 0

        if shutil.which("notify-send") is None:
            return False

        result = subprocess.run(
            [
                "notify-send",
                "-a",
                _APP_NAME,
                "-t",
                "5000",
                title,
                body,
            ],
            capture_output=True,
            timeout=5,
            check=False,
            env=_desktop_env(),
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        logger.debug("desktop notification failed", exc_info=True)
        return False


def _send_in_thread(title: str, body: str) -> None:
    """Dispatch one desktop notification on a daemon thread"""
    threading.Thread(
        target=send_desktop_notification,
        args=(title, body),
        daemon=True,
        name="desktop-notification",
    ).start()


def notifications_enabled() -> bool:
    """Read whether desktop notifications are enabled"""
    return bool(config_get(key="notifications_enabled", default=True))


def _passes_gates(elapsed: float | None) -> bool:
    """Apply notification duration, focus, and duplicate-suppression gates"""

    if not notifications_enabled():
        return False

    if elapsed is None or elapsed < 60.0:
        return False

    if is_terminal_focused():
        return False

    global _last_notify_monotonic
    now = time.monotonic()

    if now - _last_notify_monotonic < 5.0:
        return False

    _last_notify_monotonic = now
    return True


def notify_turn_finished(
    elapsed: float | None,
    *,
    cancelled: bool = False,
    poll: bool = False,
) -> bool:
    """Schedule a completion notification when the turn passes all gates"""

    if poll or has_running_work() or not _passes_gates(elapsed=elapsed):
        return False

    if cancelled:
        body = t(
            key="notifications.cancelled_body", time=format_duration(seconds=elapsed or 0.0)
        )
    else:
        body = t(key="notifications.done_body", time=format_duration(seconds=elapsed or 0.0))

    _send_in_thread(title=_APP_NAME, body=body)
    return True


def notify_test() -> None:
    """Send the settings test notification without completion gates"""
    _send_in_thread(title=_APP_NAME, body=t(key="notifications.test_body"))
