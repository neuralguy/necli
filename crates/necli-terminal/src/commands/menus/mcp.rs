use super::super::definitions::contracts::{CommandUi, MenuItem};
use super::_style::confirm_server_delete;
use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails};
use crate::{
    application::integrations::service::IntegrationRuntime, core::ports::settings::SettingsPort,
    interfaces::shared::localization::Localization,
};
use necli_tools::integrations::runtime::RuntimeIntegrationService;
use serde_json::{json, Map, Value};
use std::{collections::BTreeSet, sync::Arc};

async fn reconnect_one<R: IntegrationRuntime<Error = String> + Send + 'static>(
    service: Arc<RuntimeIntegrationService<R>>,
    id: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let text = Localization::new(settings).t(
        "mcp.connecting_one",
        json!({"name":id}).as_object().unwrap(),
    )?;
    let _spinner = super::_style::with_spinner(ui, text);
    let result = tokio::task::spawn_blocking(move || service.lock().reconnect_mcp(Some(&id))).await;
    result.map_err(|e| e.to_string())??;
    Ok(())
}
async fn add_interactive<R: IntegrationRuntime<Error = String> + Send + 'static>(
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
    let Some(choice) = ui
        .detailed_card(
            tr("mcp.transport"),
            String::new(),
            vec![MenuItem::label("stdio"), MenuItem::label("HTTP")],
            0,
            CardDetails::default(),
        )
        .await
    else {
        return Ok(());
    };
    let Some(id) = ui
        .ask_text(format!("{}:", tr("mcp.field_server_id")), None)
        .await
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    if service.lock().mcp_config(&id)?.is_some() {
        return Ok(());
    }
    let mut config = json!({"id":id,"enabled":true}).as_object().unwrap().clone();
    if choice == 1 {
        let Some(url) = ui
            .ask_text(format!("{}:", tr("mcp.field_url")), None)
            .await
            .filter(|s| !s.is_empty())
        else {
            return Ok(());
        };
        let Some(headers) = ui.ask_secret(format!("{}:", tr("mcp.field_headers"))).await else {
            return Ok(());
        };
        config.insert("transport".into(), "http".into());
        config.insert("url".into(), url.into());
        if !headers.is_empty() {
            let Ok(value) = serde_json::from_str::<Map<String, Value>>(&headers) else {
                return Err(tr("mcp.invalid_headers"));
            };
            config.insert("headers".into(), Value::Object(value));
        }
    } else {
        let Some(command) = ui
            .ask_text(format!("{}:", tr("mcp.field_command")), None)
            .await
            .filter(|s| !s.is_empty())
        else {
            return Ok(());
        };
        let Some(args) = ui
            .ask_text(
                format!("{} ({}):", tr("mcp.field_args"), tr("mcp.field_args_hint")),
                None,
            )
            .await
        else {
            return Ok(());
        };
        let Some(env) = ui
            .ask_text(
                format!("{} ({}):", tr("mcp.field_env"), tr("mcp.field_env_hint")),
                None,
            )
            .await
        else {
            return Ok(());
        };
        let env = env
            .split_whitespace()
            .filter_map(|token| token.split_once('='))
            .map(|(key, value)| (key.into(), value.into()))
            .collect::<Map<String, Value>>();
        config.insert("transport".into(), "stdio".into());
        config.insert("command".into(), command.into());
        config.insert(
            "args".into(),
            json!(args.split_whitespace().collect::<Vec<_>>()),
        );
        config.insert("env".into(), Value::Object(env));
    }
    service.lock().add_mcp_config(config)?;
    reconnect_one(service, id, settings, ui).await
}

pub async fn mcp_interactive<R: IntegrationRuntime<Error = String> + Send + 'static>(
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
        let servers = service.lock().mcp_configs()?;
        let mut items = servers
            .iter()
            .map(|cfg| {
                let hint = if cfg
                    .get("transport")
                    .and_then(Value::as_str)
                    .unwrap_or("stdio")
                    == "stdio"
                {
                    let args = cfg
                        .get("args")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .filter_map(Value::as_str)
                        .collect::<Vec<_>>()
                        .join(" ");
                    format!(
                        "{} {args}",
                        cfg.get("command")
                            .and_then(Value::as_str)
                            .unwrap_or_default()
                    )
                    .trim()
                    .to_owned()
                } else {
                    cfg.get("url")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .into()
                };
                MenuItem {
                    label: cfg["id"].as_str().unwrap_or_default().into(),
                    hint,
                    value: mark(cfg.get("enabled").and_then(Value::as_bool).unwrap_or(true)),
                }
            })
            .collect::<Vec<_>>();
        items.extend([
            MenuItem::label(tr("mcp.add_server")),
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
        decorations.push(CardDecoration::default());
        decorations.push(CardDecoration {
            label_role: "error",
            ..Default::default()
        });
        let details = CardDetails {
            status: std::mem::take(&mut error),
            status_role: "error",
            facts: if servers.is_empty() {
                vec![tr("mcp.no_servers")]
            } else {
                Vec::new()
            },
            decorations,
            ..Default::default()
        };
        let (choice, checked) = ui
            .choose_detailed_marked(
                tr("mcp.title"),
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
                add_interactive(service.clone(), settings, ui).await?;
            } else if i == n + 1 {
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
                        owner.disconnect_mcp(&id)?;
                        owner.remove_mcp_config(&id)?;
                    }
                    Ok::<(), String>(())
                })
                .await
                .map_err(|e| e.to_string())??;
                selected_ids.clear();
                cursor = 0;
            } else if let Some(cfg) = servers.get(i) {
                let id = cfg["id"]
                    .as_str()
                    .ok_or("Expected an MCP server ID")?
                    .to_owned();
                let enabled = !cfg.get("enabled").and_then(Value::as_bool).unwrap_or(true);
                service.lock().set_mcp_enabled(&id, enabled)?;
                if enabled {
                    reconnect_one(service.clone(), id, settings, ui).await?;
                } else {
                    let owner = service.clone();
                    tokio::task::spawn_blocking(move || owner.lock().disconnect_mcp(&id))
                        .await
                        .map_err(|e| e.to_string())??;
                }
            }
            Ok::<(), String>(())
        }
        .await;
        if let Err(message) = result {
            error = message;
        }
    }
}
