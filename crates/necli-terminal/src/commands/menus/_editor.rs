use std::path::Path;

pub fn editor_command() -> String {
    editor_command_with(std::env::var("EDITOR").ok(), cfg!(windows))
}

#[doc(hidden)]
pub fn editor_command_with(configured: Option<String>, windows: bool) -> String {
    configured.unwrap_or_else(|| if windows { "notepad" } else { "nano" }.into())
}

pub async fn open_in_editor(path: &Path) -> Result<(), String> {
    let editor = editor_command();
    let status = tokio::process::Command::new(&editor)
        .arg(path)
        .kill_on_drop(true)
        .status()
        .await
        .map_err(|error| format!("{editor}: {error}"))?;

    if status.success() {
        Ok(())
    } else {
        Err(format!("{editor}: {status}"))
    }
}
