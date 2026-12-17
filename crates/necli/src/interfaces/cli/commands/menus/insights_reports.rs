use super::_style::{danger_confirm_delete, facts_line, list_card};
use crate::{
    core::ports::settings::SettingsPort,
    interfaces::{
        cli::{
            commands::definitions::contracts::{CommandUi, MenuItem},
            ui::overlays::{CardDecoration, CardDetails, ChoiceOverlay},
        },
        shared::localization::Localization,
    },
};
use serde_json::json;
use std::path::{Path, PathBuf};

pub async fn insights_reports_interactive(
    list: impl Fn() -> Result<Vec<PathBuf>, String>,
    delete: impl Fn(&Path) -> Result<(), String>,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let local = Localization::new(settings);
    let t = |key: &str, args: serde_json::Value| {
        local
            .t(key, args.as_object().unwrap())
            .unwrap_or_else(|_| key.into())
    };
    let mut cursor = 0;
    loop {
        let reports = list()?;
        // Do not mount a CardMenu with no items.
        if reports.is_empty() {
            return Ok(());
        }
        let items = reports
            .iter()
            .map(|path| MenuItem {
                label: path
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned(),
                hint: t("insights.reports.file_hint", json!({"path":path})),
                ..Default::default()
            })
            .collect();
        let count = facts_line(
            &[
                &t("insights.reports.count", json!({})),
                &reports.len().to_string(),
            ],
            settings,
        );
        let Some(choice) = list_card(
            ui,
            t("insights.reports.title", json!({})),
            items,
            cursor,
            CardDetails {
                facts: vec![count],
                ..Default::default()
            },
            false,
        )
        .await
        else {
            return Ok(());
        };
        let Some(report) = reports.get(choice) else {
            continue;
        };
        cursor = choice;
        let name = report
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned();
        let actions = ["edit", "delete"]
            .into_iter()
            .map(|action| MenuItem {
                label: t(&format!("insights.reports.{action}"), json!({})),
                hint: t(&format!("insights.reports.{action}_hint"), json!({})),
                ..Default::default()
            })
            .collect();
        let path = report.display().to_string();
        let details = CardDetails {
            facts: vec![path.clone()],
            decorations: vec![
                CardDecoration {
                    label_role: "action",
                    ..Default::default()
                };
                2
            ],
            ..Default::default()
        };
        match ui
            .choose_local(
                name.clone(),
                path,
                actions,
                0,
                false,
                Box::new(move |request| {
                    Box::new(ChoiceOverlay::expanded_list_card(request, details))
                }),
            )
            .await
        {
            Some(0) => ui.open_editor(report.clone()).await?,
            Some(1)
                if danger_confirm_delete(
                    t("insights.reports.delete_q", json!({"name":name})),
                    settings,
                    ui,
                )
                .await =>
            {
                delete(report)?
            }
            _ => (),
        }
    }
}
