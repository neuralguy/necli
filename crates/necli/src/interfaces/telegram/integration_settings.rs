use super::{
    commands::MenuResult,
    settings_panel::{action, layout, Action, SettingsPanel},
};
use crate::core::models::primitives::JsonMap;
use futures::future::BoxFuture;
use serde_json::{json, Value};
type Screen = BoxFuture<'static, MenuResult>;
async fn add_mcp(mut p: SettingsPanel, page: usize, transport: &str) -> MenuResult {
    let Some(server) = p
        .ask(&p.t("mcp.field_server_id"), false, false)
        .await?
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    let integrations = p.services.integrations.clone();
    if integrations.lock().mcp_config(&server)?.is_some() {
        return Err(server);
    }
    let mut config = json!({"id":server,"transport":transport,"enabled":true});
    if transport == "http" {
        let Some(url) = p
            .ask(&p.t("mcp.field_url"), false, false)
            .await?
            .filter(|s| !s.is_empty())
        else {
            return Ok(());
        };
        let Some(headers) = p.ask(&p.t("mcp.field_headers"), true, false).await? else {
            return Ok(());
        };
        config["url"] = url.into();
        if !headers.is_empty() {
            config["headers"] = serde_json::from_str(&headers).map_err(|e| e.to_string())?;
        }
    } else {
        let Some(command) = p
            .ask(&p.t("mcp.field_command"), false, false)
            .await?
            .filter(|s| !s.is_empty())
        else {
            return Ok(());
        };
        let Some(args) = p
            .ask(
                &format!("{} ({})", p.t("mcp.field_args"), p.t("mcp.field_args_hint")),
                true,
                false,
            )
            .await?
        else {
            return Ok(());
        };
        let Some(env) = p
            .ask(
                &format!("{} ({})", p.t("mcp.field_env"), p.t("mcp.field_env_hint")),
                true,
                false,
            )
            .await?
        else {
            return Ok(());
        };
        config["command"] = command.into();
        config["args"] = json!(args.split_whitespace().collect::<Vec<_>>());
        config["env"] = Value::Object(
            env.split_whitespace()
                .filter_map(|s| s.split_once('='))
                .map(|(k, v)| (k.to_owned(), v.into()))
                .collect(),
        );
    }
    integrations
        .lock()
        .add_mcp_config(config.as_object().unwrap().clone())?;
    tokio::task::spawn_blocking(move || integrations.lock().reconnect_mcp(Some(&server)))
        .await
        .map_err(|e| e.to_string())??;
    show_integrations(p, "mcp".into(), page).await
}
fn choose_transport(p: SettingsPanel, page: usize) -> Screen {
    let buttons = vec![
        ("stdio".into(), action(move |p| add_mcp(p, page, "stdio"))),
        ("HTTP".into(), action(move |p| add_mcp(p, page, "http"))),
    ];
    p.view(
        p.t("mcp.transport"),
        buttons,
        action(move |p| show_integrations(p, "mcp".into(), page)),
    )
}
fn lifecycle(kind: String, id: String, enabled: bool, remove: bool, page: usize) -> Action {
    action(move |p| async move {
        let service = p.services.integrations.clone();
        let mcp = kind == "mcp";
        tokio::task::spawn_blocking(move || -> MenuResult {
            let mut s = service.lock();
            match (mcp, remove) {
                (true, false) => {
                    s.set_mcp_enabled(&id, !enabled)?;
                    if enabled {
                        s.disconnect_mcp(&id)?;
                    } else {
                        s.reconnect_mcp(Some(&id))?;
                    }
                }
                (false, false) => {
                    s.set_lsp_enabled(&id, !enabled)?;
                    s.restart_lsp(Some(&id))?;
                }
                (true, true) => {
                    s.disconnect_mcp(&id)?;
                    s.remove_mcp_config(&id)?;
                }
                (false, true) => {
                    s.remove_lsp_config(&id)?;
                    s.stop_lsp(Some(&id))?;
                    s.restart_lsp(None)?;
                }
            }
            Ok(())
        })
        .await
        .map_err(|e| e.to_string())??;
        show_integrations(p, kind, page).await
    })
}
fn detail(p: SettingsPanel, kind: String, page: usize, config: JsonMap) -> Screen {
    let field = |key: &str| config.get(key).and_then(Value::as_str).unwrap_or_default();
    let id = field("id").to_owned();
    let enabled = config
        .get("enabled")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let connection = if config
        .get("transport")
        .and_then(Value::as_str)
        .unwrap_or("stdio")
        == "stdio"
    {
        let args = config
            .get("args")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>();
        format!("{} {}", field("command"), args.join(" "))
            .trim()
            .to_owned()
    } else {
        field("url").to_owned()
    };
    let toggle = lifecycle(kind.clone(), id.clone(), enabled, false, page);
    let remove = lifecycle(kind.clone(), id.clone(), enabled, true, page);
    let k = kind.clone();
    let reopen = action(move |p| detail(p, k, page, config));
    let buttons = vec![
        (format!("⚙ {id}: {}", p.status(enabled)), toggle),
        (
            format!("🗑 {}", p.t("api.delete")),
            action(move |p| {
                p.confirm(
                    p.tr("integrations.delete_selected_q", json!({"n":1})),
                    remove,
                    reopen,
                )
            }),
        ),
    ];
    p.show(
        id,
        buttons,
        action(move |p| show_integrations(p, kind, page)),
        connection,
        0,
        None,
    )
}
pub fn show_integrations(p: SettingsPanel, kind: String, page: usize) -> Screen {
    Box::pin(async move {
        let mut buttons = vec![];
        let configs = if kind == "mcp" {
            buttons.push((
                format!("➕ {}", p.t("mcp.add_server")),
                action(move |p| choose_transport(p, page)),
            ));
            p.services.integrations.lock().mcp_configs()?
        } else {
            let diagnostics = p.status(p.services.integrations.lock().auto_diagnostics()?);
            buttons.push((
                format!("⚙ {}: {diagnostics}", p.t("lsp.auto_diag")),
                action(move |p| async move {
                    {
                        let mut s = p.services.integrations.lock();
                        let enabled = s.auto_diagnostics()?;
                        s.set_auto_diagnostics(!enabled)?;
                    }
                    show_integrations(p, "lsp".into(), page).await
                }),
            ));
            buttons.push((
                format!("⏹ {}", p.t("lsp.stop_all")),
                action(move |p| async move {
                    let s = p.services.integrations.clone();
                    tokio::task::spawn_blocking(move || s.lock().stop_lsp(None))
                        .await
                        .map_err(|e| e.to_string())??;
                    show_integrations(p, "lsp".into(), page).await
                }),
            ));
            p.services.integrations.lock().lsp_configs()?
        };
        for config in configs {
            let status = p.status(
                config
                    .get("enabled")
                    .and_then(Value::as_bool)
                    .unwrap_or(true),
            );
            let kind = kind.clone();
            buttons.push((
                format!("🔌 {}: {status}", config["id"].as_str().unwrap_or_default()),
                action(move |p| detail(p, kind, page, config)),
            ));
        }
        p.show(
            p.t(&format!("{kind}.title")),
            buttons,
            "menu:settings".into(),
            p.t(&format!("tgm.{kind}_guide")),
            page,
            Some(layout(move |p, page| show_integrations(p, kind, page))),
        )
        .await
    })
}
