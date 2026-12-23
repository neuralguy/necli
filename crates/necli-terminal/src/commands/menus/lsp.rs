use super::super::definitions::contracts::{CommandUi, MenuItem};
use super::_style::{confirm_server_delete, facts_line};
use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails};
use crate::{
    application::integrations::service::IntegrationRuntime, core::ports::settings::SettingsPort,
    interfaces::shared::localization::Localization,
};
use necli_tools::integrations::runtime::RuntimeIntegrationService;
use serde_json::{json, Value};
use std::{collections::BTreeSet, sync::Arc};

pub async fn lsp_interactive<R: IntegrationRuntime<Error = String> + Send + 'static>(
    service: Arc<RuntimeIntegrationService<R>>,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let local = Localization::new(settings);
    let tr = |key: &str| {
        local
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let mark = |enabled| {
        settings
            .get(
                if enabled {
                    "menu_icons.enabled"
                } else {
                    "menu_icons.disabled"
                },
                if enabled { "●" } else { "○" }.into(),
            )
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    let server_decoration = |enabled| CardDecoration {
        icon: mark(enabled),
        icon_role: if enabled { "success" } else { "muted" },
        ..Default::default()
    };
    let mut cursor = 0;
    let mut selected_ids = BTreeSet::<String>::new();
    let mut error = String::new();
    loop {
        let (servers, diagnostics) = {
            let service = service.lock();
            (service.lsp_configs()?, service.auto_diagnostics()?)
        };
        let mut items = servers
            .iter()
            .map(|cfg| {
                let extensions = cfg
                    .get("extensions")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(" ");
                MenuItem {
                    label: cfg["id"].as_str().unwrap_or_default().into(),
                    hint: facts_line(
                        &[
                            cfg.get("command")
                                .and_then(Value::as_str)
                                .unwrap_or_default(),
                            &extensions,
                        ],
                        settings,
                    ),
                    value: mark(cfg.get("enabled").and_then(Value::as_bool).unwrap_or(true)),
                }
            })
            .collect::<Vec<_>>();
        items.extend([
            MenuItem {
                label: tr("lsp.auto_diag"),
                value: mark(diagnostics),
                ..Default::default()
            },
            MenuItem::label(tr("lsp.stop_all")),
            MenuItem::label(tr("integrations.delete_selected")),
        ]);
        let checked = servers
            .iter()
            .enumerate()
            .filter_map(|(i, cfg)| {
                selected_ids
                    .contains(cfg["id"].as_str().unwrap_or_default())
                    .then_some(i)
            })
            .collect();
        let mut decorations = servers
            .iter()
            .map(|cfg| {
                server_decoration(cfg.get("enabled").and_then(Value::as_bool).unwrap_or(true))
            })
            .collect::<Vec<_>>();
        decorations.extend([server_decoration(diagnostics), CardDecoration::default()]);
        decorations.push(CardDecoration {
            label_role: "error",
            ..Default::default()
        });
        let details = CardDetails {
            status: std::mem::take(&mut error),
            status_role: "error",
            facts: if servers.is_empty() {
                vec![tr("lsp.no_servers")]
            } else {
                Vec::new()
            },
            decorations,
            ..Default::default()
        };
        let (choice, checked) = ui
            .choose_detailed_marked(
                tr("lsp.title"),
                tr("integrations.menu_hint"),
                items,
                cursor,
                servers.len(),
                checked,
                details,
            )
            .await;
        selected_ids = checked
            .iter()
            .filter_map(|&i| servers.get(i)?.get("id")?.as_str().map(str::to_owned))
            .collect();
        let Some(i) = choice else {
            return Ok(());
        };
        cursor = i;
        let result = async {
            let n = servers.len();
            if i == n {
                service.lock().set_auto_diagnostics(!diagnostics)?;
            } else if i == n + 1 {
                let service = service.clone();
                tokio::task::spawn_blocking(move || service.lock().stop_lsp(None))
                    .await
                    .map_err(|e| e.to_string())??;
            } else if i == n + 2 {
                if selected_ids.is_empty() {
                    return Ok(());
                }
                let question = local.t(
                    "integrations.delete_selected_q",
                    json!({"n":selected_ids.len()}).as_object().unwrap(),
                )?;
                if !confirm_server_delete(question, settings, ui).await {
                    return Ok(());
                }
                let owner = service.clone();
                let ids = servers
                    .iter()
                    .filter_map(|cfg| cfg["id"].as_str())
                    .filter(|id| selected_ids.contains(*id))
                    .map(str::to_owned)
                    .collect::<Vec<_>>();
                tokio::task::spawn_blocking(move || {
                    let mut owner = owner.lock();
                    for id in ids {
                        owner.remove_lsp_config(&id)?;
                        owner.stop_lsp(Some(&id))?;
                    }
                    owner.restart_lsp(None)
                })
                .await
                .map_err(|e| e.to_string())??;
                selected_ids.clear();
                cursor = 0;
            } else if let Some(cfg) = servers.get(i) {
                let id = cfg["id"]
                    .as_str()
                    .ok_or("Expected a language server ID")?
                    .to_owned();
                let enabled = !cfg.get("enabled").and_then(Value::as_bool).unwrap_or(true);
                let service = service.clone();
                tokio::task::spawn_blocking(move || {
                    let mut service = service.lock();
                    service.set_lsp_enabled(&id, enabled)?;
                    service.restart_lsp(Some(&id))
                })
                .await
                .map_err(|e| e.to_string())??;
            }
            Ok::<(), String>(())
        }
        .await;
        if let Err(message) = result {
            error = message;
        }
    }
}
