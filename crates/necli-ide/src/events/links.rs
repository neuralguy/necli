use crate::{blocking, error, workspace::Workspace, Language, Result};
use std::process::Command;
use tauri::Url;

pub(super) fn response_url(url: &str, lang: Language) -> Result<Url> {
    let invalid = || {
        lang.tr(
            "Допустимы только ссылки HTTP и HTTPS",
            "Only HTTP and HTTPS links are allowed",
        )
        .to_owned()
    };
    if url.len() > 4096
        || !["https://", "http://"]
            .iter()
            .any(|prefix| url.starts_with(prefix))
        || url
            .chars()
            .any(|c| c.is_control() || c.is_whitespace() || c == '\\')
    {
        return Err(invalid());
    }
    let url = Url::parse(url).map_err(error)?;
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return Err(invalid());
    }
    Ok(url)
}

#[tauri::command]
pub async fn open_response_link(project: Workspace<'_>, url: String) -> Result<()> {
    let lang = project.lang();
    let url = response_url(&url, lang)?;
    blocking(move || {
        let program = if cfg!(target_os = "windows") {
            "explorer.exe"
        } else if cfg!(target_os = "macos") {
            "open"
        } else {
            "xdg-open"
        };
        let status = Command::new(program)
            .arg(url.as_str())
            .status()
            .map_err(error)?;
        if status.success() || (cfg!(target_os = "windows") && status.code() == Some(1)) {
            Ok(())
        } else {
            Err(lang
                .tr(
                    "Не удалось открыть ссылку в браузере",
                    "Could not open link in browser",
                )
                .into())
        }
    })
    .await
}
