use super::definitions::contracts::{CommandUi, MenuItem};
use crate::{
    core::{
        models::update::UpdateInfo,
        ports::{
            diagnostics::DiagnosticSink,
            settings::SettingsPort,
            update::{UpdateService, UPDATE_CHECK_TIMEOUT},
        },
    },
    interfaces::shared::localization::Localization,
};
use serde_json::json;
use std::sync::Arc;
use tokio::sync::oneshot;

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
    match ui.choose_when_idle(title, items).await {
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
    updates: Arc<dyn UpdateService>,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
    diagnostics: Arc<dyn DiagnosticSink>,
) {
    let (send, receive) = oneshot::channel();
    let service = updates.clone();
    let report = |kind: &str, error: String| {
        diagnostics.record(
            "warning",
            "cli.update.check_failed",
            "Update check failed",
            json!({"error": error, "error_type": kind})
                .as_object()
                .unwrap(),
        );
    };
    if let Err(error) = std::thread::Builder::new()
        .name("update-check".into())
        .spawn(move || {
            let info = service.check();
            let _ = send.send(service.should_prompt(&info).then_some(info));
        })
    {
        report("SpawnError", error.to_string());
        return;
    }

    let info = match tokio::time::timeout(UPDATE_CHECK_TIMEOUT, receive).await {
        Ok(Ok(Some(info))) => info,
        Ok(Ok(None)) | Err(_) => return,
        Ok(Err(error)) => {
            report("RecvError", error.to_string());
            return;
        }
    };
    if let Err(error) = offer_update(info, updates, settings.as_ref(), ui.as_ref()).await {
        diagnostics.record(
            "warning",
            "cli.update.offer_failed",
            "Update offer failed",
            json!({"error": error}).as_object().unwrap(),
        );
    }
}
