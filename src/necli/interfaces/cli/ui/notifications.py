from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
import threading

from necli.core.ports.background import BackgroundManager
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization

_APP_NAME = "AI Agent"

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


def send_desktop_notification(title: str, body: str, *, diagnostics) -> bool:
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
        diagnostics.record(
            level="debug",
            event_name="desktop.notification_failed",
            message="Desktop notification failed",
            values={},
        )
        return False


def _send_in_thread(title: str, body: str, *, diagnostics) -> None:
    """Dispatch one desktop notification on a daemon thread"""
    threading.Thread(
        target=send_desktop_notification,
        kwargs={"title": title, "body": body, "diagnostics": diagnostics},
        daemon=True,
        name="desktop-notification",
    ).start()


def notifications_enabled(*, settings: SettingsPort) -> bool:
    """Read whether desktop notifications are enabled"""
    return bool(settings.get(key="notifications_enabled", default=True))


class DesktopNotifications:
    """Send desktop notifications using explicitly owned runtime dependencies"""

    def __init__(
        self,
        *,
        settings: SettingsPort,
        localization: Localization,
        background: BackgroundManager,
        diagnostics: DiagnosticSink,
    ):
        """Initialize notification dependencies and duplicate-suppression state"""
        self.settings = settings
        self.localization = localization
        self.background = background
        self.diagnostics = diagnostics
        self.last_notify_monotonic = 0.0

    def notify_turn_finished(
        self,
        *,
        elapsed: float | None,
        focused: bool,
        now: float,
        cancelled: bool = False,
        poll: bool = False,
    ) -> bool:
        """Schedule a completion notification when the turn passes all gates"""
        if poll or self.background.running():
            return False

        if (
            not notifications_enabled(settings=self.settings)
            or elapsed is None
            or elapsed < 60.0
            or focused
        ):
            return False

        if now - self.last_notify_monotonic < 5.0:
            return False

        self.last_notify_monotonic = now

        if cancelled:
            body = self.localization.t(
                key="notifications.cancelled_body",
                time=self.localization.format_duration(seconds=elapsed),
            )
        else:
            body = self.localization.t(
                key="notifications.done_body",
                time=self.localization.format_duration(seconds=elapsed),
            )

        _send_in_thread(title=_APP_NAME, body=body, diagnostics=self.diagnostics)
        return True

    def notify_test(self) -> None:
        """Send the settings test notification without completion gates"""
        _send_in_thread(
            title=_APP_NAME,
            body=self.localization.t(key="notifications.test_body"),
            diagnostics=self.diagnostics,
        )
