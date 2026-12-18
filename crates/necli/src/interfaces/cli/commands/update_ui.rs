use super::definitions::contracts::{CommandUi, MenuItem};
use crate::{
    core::{
        models::update::UpdateInfo,
        ports::{diagnostics::DiagnosticSink, settings::SettingsPort, update::UpdateService},
    },
    interfaces::shared::localization::Localization,
};
use serde_json::json;
use std::{sync::Arc, time::Duration};
use tokio::task::JoinHandle;

pub async fn offer_update(
    info: UpdateInfo,
    updates: Arc<dyn UpdateService>,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings);
    let t = |key: &str, data: serde_json::Value| {
        localization
            .t(key, data.as_object().unwrap())
            .unwrap_or_else(|_| key.into())
    };
    let short = if info.remote_sha.starts_with('v') {
        &info.remote_sha
    } else {
        info.remote_sha.get(..7).unwrap_or(&info.remote_sha)
    };
    let icon = settings.get("menu_icons.unknown", "·".into());
    for line in &info.commits {
        ui.print_static(format!("  {} {line}", icon.as_str().unwrap_or_default()));
    }
    let title = t("update.available", json!({"short": short}));
    let items = ["update.apply", "update.skip", "update.skip_next"]
        .into_iter()
        .map(|key| MenuItem::label(t(key, json!({}))))
        .collect();
    match ui.choose(title, String::new(), items, 0, false).await {
        Some(2) => updates.mark_skipped_until_next(&info.remote_sha),
        Some(0) => {
            let branch = info.branch;
            let (ok, detail) = tokio::task::spawn_blocking(move || updates.apply_update(&branch))
                .await
                .map_err(|error| error.to_string())?;
            ui.print_static(match (ok, detail.as_str()) {
                (true, "") => t("update.updated", json!({"short": short})),
                (true, "sync_failed") => t("update.sync_failed", json!({})),
                (_, "dirty") => t("update.dirty", json!({})),
                _ => t("update.failed", json!({"error": detail})),
            });
        }
        _ => (),
    }
    Ok(())
}

pub async fn startup_check(
    fetch_task: Option<JoinHandle<UpdateInfo>>,
    updates: Arc<dyn UpdateService>,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
    diagnostics: Arc<dyn DiagnosticSink>,
) {
    let check = if let Some(task) = fetch_task {
        let Ok(result) = tokio::time::timeout(Duration::from_secs(5), task).await else {
            return;
        };
        result
    } else {
        let updates = updates.clone();
        tokio::task::spawn_blocking(move || updates.check()).await
    };
    let info = match check {
        Ok(info) => info,
        Err(error) => {
            diagnostics.record(
                "warning",
                "cli.update.check_failed",
                "Update check failed",
                json!({"error": error.to_string(), "error_type": "JoinError"})
                    .as_object()
                    .unwrap(),
            );
            return;
        }
    };
    if !updates.should_prompt(&info) {
        return;
    }
    if let Err(error) = offer_update(info, updates, settings.as_ref(), ui.as_ref()).await {
        diagnostics.record(
            "warning",
            "cli.update.offer_failed",
            "Update offer failed",
            json!({"error": error}).as_object().unwrap(),
        );
    }
}
