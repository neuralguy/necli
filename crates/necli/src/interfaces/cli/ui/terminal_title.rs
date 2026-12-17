use crate::{
    core::ports::diagnostics::DiagnosticSink, interfaces::shared::localization::Localization,
};
use serde_json::{Map, Value};
use std::{
    io::{self, IsTerminal, Write},
    path::Path,
    sync::atomic::{AtomicU8, Ordering},
};

const STATUSES: &[&str] = &["idle", "working", "waiting", "poll", "done"];
static CURRENT_STATUS: AtomicU8 = AtomicU8::new(0);

pub fn set_activity_status(status: &str) -> &'static str {
    let index = STATUSES.iter().position(|&s| s == status).unwrap_or(0);
    CURRENT_STATUS.store(index as u8, Ordering::Relaxed);
    STATUSES[index]
}

pub fn activity_emoji<'a>(
    status: Option<&str>,
    icons: &'a Map<String, Value>,
) -> Result<&'a str, &'static str> {
    let status =
        status.unwrap_or_else(|| STATUSES[CURRENT_STATUS.load(Ordering::Relaxed) as usize]);
    icons
        .get(status)
        .or_else(|| icons.get("idle"))
        .and_then(Value::as_str)
        .ok_or("missing idle activity icon")
}

fn safe_title(title: &str) -> String {
    title
        .replace(['\x1b', '\x07'], "")
        .replace('\n', " ")
        .trim()
        .to_owned()
}

pub fn write_title(mut out: impl Write, title: &str) -> io::Result<()> {
    let title = safe_title(title);
    if title.is_empty() {
        return Ok(());
    }
    write!(out, "\x1b]2;{title}\x07")?;
    out.flush()
}

pub fn set_terminal_title(title: &str, diagnostics: &dyn DiagnosticSink) {
    let out = io::stdout();
    if title.is_empty()
        || !out.is_terminal()
        || std::env::var_os("TERM").is_some_and(|s| s == "dumb")
    {
        return;
    }
    if write_title(out.lock(), title).is_err() {
        diagnostics.record(
            "debug",
            "terminal.title_write_failed",
            "Terminal title write failed",
            &Map::new(),
        );
    }
}

pub fn reset_terminal_title(diagnostics: &dyn DiagnosticSink) {
    set_terminal_title("Terminal", diagnostics);
}

pub fn session_title(
    session_title: &str,
    status: Option<&str>,
    localization: &Localization<'_>,
    icons: &Map<String, Value>,
    cwd: &Path,
) -> Result<String, String> {
    let title = session_title.trim();
    let fallback;
    let title = if title.is_empty() {
        fallback = localization.t("sh.new_chat", &Map::new())?;
        &fallback
    } else {
        title
    };
    let cwd = cwd.file_name().unwrap_or(cwd.as_os_str()).to_string_lossy();
    let prefix = activity_emoji(status, icons)?;
    Ok(if prefix.is_empty() {
        format!("{cwd} — {title}")
    } else {
        format!("{prefix} {cwd} — {title}")
    })
}

pub fn set_session_terminal_title(
    session: &str,
    status: Option<&str>,
    localization: &Localization<'_>,
    icons: &Map<String, Value>,
    diagnostics: &dyn DiagnosticSink,
) -> Result<(), String> {
    let status = status.map(set_activity_status);
    let cwd = std::env::current_dir().map_err(|e| e.to_string())?;
    set_terminal_title(
        &session_title(session, status, localization, icons, &cwd)?,
        diagnostics,
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn title_osc_sanitizes_control_sequence_delimiters() {
        let mut bytes = Vec::new();
        write_title(&mut bytes, " \x1bproject\nstate\x07 ").unwrap();
        assert_eq!(bytes, b"\x1b]2;project state\x07");
    }
}
