use std::path::Path;

pub fn editor_command() -> String {
    editor_command_with(std::env::var("EDITOR").ok(), cfg!(windows))
}

#[doc(hidden)]
pub fn editor_command_with(configured: Option<String>, windows: bool) -> String {
    configured.unwrap_or_else(|| if windows { "notepad" } else { "nano" }.into())
}

pub async fn open_in_editor(path: &Path) -> Result<(), String> {
    tokio::process::Command::new(editor_command())
        .arg(path)
        .kill_on_drop(true)
        .status()
        .await
        .map(|_| ())
        .map_err(|error| error.to_string())
}
