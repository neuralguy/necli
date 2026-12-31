use super::super::definitions::contracts::{CommandContext, MenuItem, SlashResult, TextValidator};
use crate::application::sandbox::{parse_sandbox_directories, SandboxMode, SandboxSettings};
use serde_json::json;
use std::{path::PathBuf, sync::Arc};

pub async fn sandbox_interactive(context: &CommandContext) -> Result<SlashResult, String> {
    let workspace = PathBuf::from(&context.session.lock().working_dir);
    let workspace = if workspace.as_os_str().is_empty() {
        PathBuf::from(".")
    } else {
        workspace
    };
    let modes = [
        SandboxMode::All,
        SandboxMode::Workspace,
        SandboxMode::Custom,
    ];
    loop {
        let saved = SandboxSettings::load(context.settings.as_ref())?;
        let items = modes
            .iter()
            .map(|mode| MenuItem::label(context.tr(&format!("sandbox.mode.{}", mode.value()))))
            .collect();
        let active = modes
            .iter()
            .position(|mode| *mode == saved.mode)
            .unwrap_or_default();
        let resolved = workspace
            .canonicalize()
            .unwrap_or_else(|_| workspace.clone());
        let scope = context.localization().t(
            "sandbox.scope",
            json!({"path":resolved}).as_object().unwrap(),
        )?;
        let Some(mode) = context
            .ui
            .choose_compact(
                context.tr("sandbox.title"),
                format!("{scope}\n{}", context.tr("sandbox.shell")),
                items,
                active,
                false,
            )
            .await
            .and_then(|choice| modes.get(choice).copied())
        else {
            return Ok(SlashResult::default());
        };
        let directories = if mode == SandboxMode::Custom {
            let initial = saved
                .directories
                .iter()
                .map(|dir| dir.to_string_lossy())
                .collect::<Vec<_>>()
                .join("; ");
            let invalid = context.tr("sandbox.invalid_directories");
            let owned = workspace.clone();
            let validator: TextValidator = Arc::new(move |input| {
                parse_sandbox_directories(input, &owned)
                    .err()
                    .map(|_| invalid.clone())
            });
            let Some(value) = context
                .ui
                .ask_text_default(context.tr("sandbox.directories"), initial, Some(validator))
                .await
            else {
                continue;
            };
            parse_sandbox_directories(&value, &workspace)?
        } else {
            saved.directories
        };
        SandboxSettings { mode, directories }.save(context.settings.as_ref())?;
    }
}
