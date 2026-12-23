use super::{
    commands::MenuResult,
    settings_panel::{action, layout, Action, SettingsPanel},
    skill_settings::skills,
    view_helpers::escape_html,
};
use crate::{
    application::skills::service::format_skill_instructions,
    core::{
        models::{primitives::JsonMap, telegram::IncomingMessage},
        ports::plugins::PluginManager,
    },
};
use futures::future::BoxFuture;
use serde_json::Value;
type Screen = BoxFuture<'static, MenuResult>;
fn field<'a>(item: &'a JsonMap, key: &str) -> &'a str {
    item.get(key).and_then(Value::as_str).unwrap_or_default()
}
async fn operation<T: Send + 'static>(
    p: &SettingsPanel,
    f: impl FnOnce(&dyn PluginManager) -> MenuResult<T> + Send + 'static,
) -> MenuResult<T> {
    let manager = p
        .services
        .plugins
        .clone()
        .ok_or("Plugin manager is not configured")?;
    tokio::task::spawn_blocking(move || f(manager.as_ref()))
        .await
        .map_err(|e| e.to_string())?
}
fn apply(
    f: impl FnOnce(&dyn PluginManager) -> MenuResult + Clone + Send + Sync + 'static,
    refresh: Action,
    deactivate: Option<String>,
) -> Action {
    action(move |p| async move {
        operation(&p, f).await?;
        if let Some(plugin) = deactivate {
            let service = skills(&p)?;
            let active = service.state.lock().active.clone();
            for name in active {
                if name.starts_with(&format!("{plugin}:")) {
                    service.deactivate(&name);
                }
            }
        }
        let integrations = p.services.integrations.clone();
        tokio::task::spawn_blocking(move || integrations.lock().reconnect_mcp(None))
            .await
            .map_err(|e| e.to_string())??;
        refresh.run(p).await
    })
}
fn install(source: String, refresh: Action) -> Action {
    apply(move |m| m.install(&source).map(|_| ()), refresh, None)
}
fn package(p: SettingsPanel, market: JsonMap, entry: JsonMap, reopen: Action) -> Screen {
    let source = format!("{}@{}", field(&entry, "name"), field(&market, "name"));
    let mut detail = format!(
        "{}\n\n{}: {}",
        field(&entry, "description"),
        p.t("plugin.repository"),
        field(&market, "source")
    );
    let version = field(&entry, "version");
    if !version.is_empty() {
        detail.push_str(&format!("\n{}: {version}", p.t("plugin.version")));
    }
    let buttons = vec![(
        format!("⬇ {}", p.t("plugin.install")),
        install(source.clone(), reopen.clone()),
    )];
    p.show(source, buttons, reopen, detail, 0, None)
}
fn browse(p: SettingsPanel, market: JsonMap, catalog: Action, page: usize) -> Screen {
    Box::pin(async move {
        let name = field(&market, "name").to_owned();
        let query = name.clone();
        let entries = operation(&p, move |m| m.discover(&query)).await?;
        let reopen = {
            let (market, catalog) = (market.clone(), catalog.clone());
            action(move |p| browse(p, market, catalog, page))
        };
        let remove = {
            let (catalog, name, reopen) = (catalog.clone(), name.clone(), reopen.clone());
            action(move |p| {
                let title = format!("{}: {name}", p.t("plugin.marketplace_remove"));
                p.confirm(
                    title,
                    action(move |p| async move {
                        operation(&p, move |m| m.remove_marketplace(&name)).await?;
                        catalog.run(p).await
                    }),
                    reopen,
                )
            })
        };
        let mut buttons = vec![(format!("🗑 {}", p.t("plugin.marketplace_remove")), remove)];
        for entry in entries {
            let (market, reopen) = (market.clone(), reopen.clone());
            buttons.push((
                format!("🧩 {}", field(&entry, "name")),
                action(move |p| package(p, market, entry, reopen)),
            ));
        }
        p.show(
            name,
            buttons,
            catalog,
            field(&market, "source").to_owned(),
            page,
            None,
        )
        .await
    })
}
fn marketplaces(p: SettingsPanel, back: Action, page: usize) -> Screen {
    Box::pin(async move {
        let catalog = {
            let back = back.clone();
            action(move |p| marketplaces(p, back, page))
        };
        let add = {
            let catalog = catalog.clone();
            action(move |mut p| async move {
                let Some(source) = p
                    .ask(&p.t("plugin.source"), false, false)
                    .await?
                    .filter(|s| !s.is_empty())
                else {
                    return Ok(());
                };
                operation(&p, move |m| m.add_marketplace(&source)).await?;
                catalog.run(p).await
            })
        };
        let mut buttons = vec![(format!("➕ {}", p.t("plugin.marketplace_add")), add)];
        for market in operation(&p, |m| m.marketplaces()).await? {
            let catalog = catalog.clone();
            buttons.push((
                format!("🧩 {}", field(&market, "name")),
                action(move |p| browse(p, market, catalog, 0)),
            ));
        }
        p.show(
            p.t("plugin.marketplaces"),
            buttons,
            back,
            String::new(),
            page,
            None,
        )
        .await
    })
}
fn instructions(p: SettingsPanel, name: String, reopen: Action) -> Screen {
    Box::pin(async move {
        let mut buttons = vec![];
        for skill in skills(&p)?
            .list()?
            .into_iter()
            .filter(|s| s.name.starts_with(&format!("{name}:")))
        {
            let reopen = reopen.clone();
            let instruction = skill.name;
            buttons.push((
                format!("▶ {instruction}"),
                action(move |p| async move {
                    let Some(skill) = skills(&p)?.load(&instruction)? else {
                        return Err(instruction);
                    };
                    let (Some(queue), Some(chat_id)) =
                        (p.bridge.incoming_queue(), p.bridge.chat_id())
                    else {
                        return Err(instruction);
                    };
                    let text = format_skill_instructions(&skill, Some(""))?;
                    let message_id = p
                        .bridge
                        .say(&format!("▶ {}", escape_html(&instruction)))
                        .await;
                    queue.put_nowait(IncomingMessage {
                        text,
                        chat_id,
                        message_id,
                        ..Default::default()
                    })?;
                    reopen.run(p).await
                }),
            ));
        }
        let info = if buttons.is_empty() {
            p.t("plugin.no_instructions")
        } else {
            String::new()
        };
        p.show(p.t("plugin.run"), buttons, reopen, info, 0, None)
            .await
    })
}
fn detail(p: SettingsPanel, name: String, back: Action) -> Screen {
    Box::pin(async move {
        let entries = operation(&p, |m| m.list()).await?;
        let Some(entry) = entries.iter().find(|e| field(e, "name") == name) else {
            return back.run(p).await;
        };
        let reopen = {
            let (name, back) = (name.clone(), back.clone());
            action(move |p| detail(p, name, back))
        };
        let run = {
            let (name, reopen) = (name.clone(), reopen.clone());
            action(move |p| instructions(p, name, reopen))
        };
        let enabled = entry["enabled"].as_bool().unwrap_or_default();
        let toggle_key = if enabled {
            "plugin.disable"
        } else {
            "plugin.enable"
        };
        let toggle = {
            let id = name.clone();
            apply(
                move |m| m.set_enabled(&id, !enabled),
                reopen.clone(),
                enabled.then(|| name.clone()),
            )
        };
        let update = {
            let id = name.clone();
            apply(
                move |m| m.update(&id).map(|_| ()),
                reopen.clone(),
                Some(name.clone()),
            )
        };
        let remove = {
            let (id, back) = (name.clone(), back.clone());
            let task = apply(move |m| m.remove(&id), back, Some(name.clone()));
            let title = format!("{}: {name}", p.t("plugin.remove"));
            action(move |p| p.confirm(title, task, reopen))
        };
        let buttons = vec![
            (format!("▶ {}", p.t("plugin.run")), run),
            (format!("⚙ {}", p.t(toggle_key)), toggle),
            (format!("🔄 {}", p.t("plugin.update")), update),
            (format!("🗑 {}", p.t("plugin.remove")), remove),
        ];
        let detail = format!(
            "{} · {}\n\n{}",
            field(entry, "version"),
            field(entry, "source"),
            field(entry, "description")
        );
        p.show(name, buttons, back, detail, 0, None).await
    })
}
pub fn show_plugins(p: SettingsPanel, page: usize) -> Screen {
    Box::pin(async move {
        let entries = operation(&p, |m| m.list()).await?;
        let back = action(move |p| show_plugins(p, page));
        let direct = {
            let back = back.clone();
            action(move |mut p| async move {
                let Some(source) = p
                    .ask(&p.t("plugin.source"), false, false)
                    .await?
                    .filter(|s| !s.is_empty())
                else {
                    return Ok(());
                };
                install(source, back).run(p).await
            })
        };
        let markets = {
            let back = back.clone();
            action(move |p| marketplaces(p, back, 0))
        };
        let mut buttons = vec![
            (format!("⬇ {}", p.t("plugin.install")), direct),
            (format!("🧩 {}", p.t("plugin.marketplaces")), markets),
        ];
        for entry in entries {
            let name = field(&entry, "name").to_owned();
            let back = back.clone();
            buttons.push((
                format!(
                    "🧩 {name}: {}",
                    p.status(entry["enabled"].as_bool().unwrap_or_default())
                ),
                action(move |p| detail(p, name, back)),
            ));
        }
        p.show(
            p.t("plugin.title"),
            buttons,
            "menu:settings".into(),
            p.t("tgm.plugins_guide"),
            page,
            Some(layout(show_plugins)),
        )
        .await
    })
}
