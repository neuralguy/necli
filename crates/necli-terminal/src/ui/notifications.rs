use crate::{
    core::ports::{
        background::BackgroundManager, diagnostics::DiagnosticSink, settings::SettingsPort,
    },
    interfaces::shared::localization::Localization,
};
use serde_json::json;
use std::{
    process::{Command, Stdio},
    sync::{Arc, LazyLock, Mutex},
    time::{Duration, Instant},
};
use wait_timeout::ChildExt;

const APP_NAME: &str = "AI Agent";
static ORIGINAL_DISPLAY: LazyLock<Option<std::ffi::OsString>> =
    LazyLock::new(|| std::env::var_os("DISPLAY"));
static ORIGINAL_WAYLAND_DISPLAY: LazyLock<Option<std::ffi::OsString>> =
    LazyLock::new(|| std::env::var_os("WAYLAND_DISPLAY"));

fn paste_display(command: &mut Command) {
    if let Some(display) = ORIGINAL_DISPLAY.as_ref() {
        command.env("DISPLAY", display);
    } else if std::env::var_os("DISPLAY").is_some_and(|value| value == ":99") {
        command.env("DISPLAY", ":0");
    }
    if let Some(display) = ORIGINAL_WAYLAND_DISPLAY.as_ref() {
        command.env("WAYLAND_DISPLAY", display);
    }
}
pub fn windows_toast_command(title: &str, body: &str) -> Vec<String> {
    let xml=format!("<toast><visual><binding template='ToastGeneric'><text>{}</text><text>{}</text></binding></visual></toast>",
        html_escape::encode_text(title),html_escape::encode_text(body)).replace('\'', "''");
    let script=format!(concat!(
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;",
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;",
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;",
        "$xml.LoadXml('{}');",
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml;",
        "$appId = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe';",
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)"
    ),xml);
    vec![
        "powershell".into(),
        "-NoProfile".into(),
        "-NonInteractive".into(),
        "-Command".into(),
        script,
    ]
}
pub fn send_desktop_notification(
    title: &str,
    body: &str,
    diagnostics: &dyn DiagnosticSink,
) -> bool {
    let mut command;
    let mut timeout = Duration::from_secs(5);
    if cfg!(windows) {
        let args = windows_toast_command(title, body);
        command = Command::new(&args[0]);
        command.args(&args[1..]);
        timeout = Duration::from_secs(10);
    } else if cfg!(target_os = "macos") {
        let quote = |s: &str| s.replace('\\', "\\\\").replace('"', "\\\"");
        command = Command::new("osascript");
        command.args([
            "-e",
            &format!(
                "display notification \"{}\" with title \"{}\"",
                quote(body),
                quote(title)
            ),
        ]);
    } else {
        command = Command::new("notify-send");
        command.args(["-a", APP_NAME, "-t", "5000", "--", title, body]);
        paste_display(&mut command);
    }
    let result = (|| {
        let mut child = command
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        match child.wait_timeout(timeout)? {
            Some(status) => Ok::<_, std::io::Error>(status.success()),
            None => {
                let _ = child.kill();
                let _ = child.wait();
                Ok(false)
            }
        }
    })();
    if let Err(error) = &result {
        if error.kind() != std::io::ErrorKind::NotFound {
            diagnostics.record(
                "debug",
                "desktop.notification_failed",
                "Desktop notification failed",
                &Default::default(),
            );
        }
    }
    result.unwrap_or(false)
}

pub fn notifications_enabled(settings: &dyn SettingsPort) -> bool {
    settings
        .get("notifications_enabled", true.into())
        .as_bool()
        .unwrap_or(true)
}
pub type NotificationSender = Arc<dyn Fn(String, String) + Send + Sync>;
pub struct DesktopNotifications {
    pub settings: Arc<dyn SettingsPort>,
    pub background: Arc<dyn BackgroundManager>,
    pub sender: NotificationSender,
    last: Mutex<Option<Instant>>,
}
impl DesktopNotifications {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        background: Arc<dyn BackgroundManager>,
        diagnostics: Arc<dyn DiagnosticSink>,
    ) -> Self {
        let _ = LazyLock::force(&ORIGINAL_DISPLAY);
        let _ = LazyLock::force(&ORIGINAL_WAYLAND_DISPLAY);
        let sender = Arc::new(move |title: String, body: String| {
            let owner = diagnostics.clone();
            let _ = std::thread::Builder::new()
                .name("desktop-notification".into())
                .spawn(move || send_desktop_notification(&title, &body, owner.as_ref()));
        });
        Self::with_sender(settings, background, sender)
    }
    pub fn with_sender(
        settings: Arc<dyn SettingsPort>,
        background: Arc<dyn BackgroundManager>,
        sender: NotificationSender,
    ) -> Self {
        Self {
            settings,
            background,
            sender,
            last: Mutex::new(None),
        }
    }
    pub fn notify_turn_finished(
        &self,
        elapsed: Option<f64>,
        focused: bool,
        now: Instant,
        cancelled: bool,
        poll: bool,
    ) -> bool {
        if cancelled
            || poll
            || focused
            || self.background.running()
            || !notifications_enabled(self.settings.as_ref())
        {
            return false;
        }
        let Some(elapsed) = elapsed.filter(|n| *n >= 60.0) else {
            return false;
        };
        let Ok(mut last) = self.last.lock() else {
            return false;
        };
        if last.is_some_and(|previous| {
            now.saturating_duration_since(previous) < Duration::from_secs(5)
        }) {
            return false;
        }
        *last = Some(now);
        drop(last);
        let localization = Localization::new(self.settings.as_ref());
        let time = localization.format_duration(elapsed, false, false);
        let body = localization
            .t(
                "notifications.done_body",
                json!({"time":time}).as_object().unwrap(),
            )
            .unwrap_or_default();
        (self.sender)(APP_NAME.into(), body);
        true
    }
    pub fn notify_test(&self) {
        let localization = Localization::new(self.settings.as_ref());
        let body = localization
            .t("notifications.test_body", &Default::default())
            .unwrap_or_default();
        (self.sender)(APP_NAME.into(), body);
    }
}
