use super::super::definitions::contracts::{CommandUi, MenuItem, MenuPresentation};
use super::_style::{confirm_delete, facts_line};
use crate::{
    application::tools::service::ToolService,
    core::ports::{frontend_settings::PermissionSettings, settings::SettingsPort},
    localization::Localization,
};
use serde_json::{json, Value};

enum PermissionPage {
    Catalog { cursor: usize },
    Detail { state: String },
    Scope,
}

async fn choose_permission(
    ui: &dyn CommandUi,
    title: String,
    facts: String,
    items: Vec<MenuItem>,
    page: PermissionPage,
) -> Option<usize> {
    let (selected, catalog, state) = match page {
        PermissionPage::Catalog { cursor } => (cursor, true, String::new()),
        PermissionPage::Detail { state } => (0, false, state),
        PermissionPage::Scope => (0, false, String::new()),
    };
    ui.choose_local(
        title,
        facts,
        items,
        selected,
        catalog,
        MenuPresentation::Permissions { state },
    )
    .await
}

async fn tool_detail_menu(
    tool: &str,
    permissions: &dyn PermissionSettings,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings);
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let state = permissions.get_decision(tool);
    let scope = permissions
        .get_scope(tool)
        .map(|scope| tr(&format!("perms.scope.{scope}")))
        .unwrap_or_default();
    let entries = [
        (
            "perms.allow_session_long",
            "perms.allow_session_hint_short",
            "allow",
            "session",
        ),
        (
            "perms.allow_process_long",
            "perms.allow_process_hint_short",
            "allow",
            "process",
        ),
        (
            "perms.allow_forever_long",
            "perms.allow_forever_hint_short",
            "allow",
            "forever",
        ),
        ("perms.deny_session_long", "", "deny", "session"),
        ("perms.deny_forever_long", "", "deny", "forever"),
        ("perms.reset_one", "perms.reset_one_hint", "", ""),
    ];
    let items = entries
        .iter()
        .map(|(label, hint, _, _)| MenuItem {
            label: tr(label),
            hint: if hint.is_empty() {
                String::new()
            } else {
                tr(hint)
            },
            value: String::new(),
        })
        .collect();
    let text = localization.t(
        "perms.detail_title",
        json!({"name":tool}).as_object().unwrap(),
    )?;
    let subtitle = facts_line(&[&text, &scope], settings);
    let Some(choice) = choose_permission(
        ui,
        tool.into(),
        subtitle,
        items,
        PermissionPage::Detail { state },
    )
    .await
    else {
        return Ok(());
    };
    if let Some((_, _, decision, scope)) = entries.get(choice) {
        if decision.is_empty() {
            permissions.reset_tool(tool)?;
        } else {
            permissions.set_decision(tool, decision, scope)?;
        }
    }
    Ok(())
}

pub async fn permissions_interactive(
    permissions: &dyn PermissionSettings,
    tools: &ToolService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings);
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let mut cursor = 0;
    loop {
        let names = tools
            .list_tools(false)
            .iter()
            .filter_map(|tool| tool.get("name").and_then(Value::as_str).map(str::to_owned))
            .filter(|name| tools.catalog.requires_permission(name))
            .collect::<Vec<_>>();
        let mut counts = [0usize; 3];
        let mut items = names
            .iter()
            .map(|name| {
                let decision = permissions.get_decision(name);
                let scope = permissions
                    .get_scope(name)
                    .map(|scope| tr(&format!("perms.scope.{scope}")))
                    .unwrap_or_default();
                let index = match decision.as_str() {
                    "allow" => 0,
                    "deny" => 1,
                    _ => 2,
                };
                counts[index] += 1;
                MenuItem {
                    label: name.clone(),
                    hint: scope,
                    value: decision,
                }
            })
            .collect::<Vec<_>>();
        items.push(MenuItem::separator());
        items.extend(["allow_all", "reset_all"].map(|key| MenuItem {
            label: tr(&format!("perms.{key}")),
            hint: tr(&format!("perms.{key}_hint")),
            value: String::new(),
        }));
        let subtitle = facts_line(
            &[
                &format!("{} allow", counts[0]),
                &format!("{} deny", counts[1]),
                &format!("{} ask", counts[2]),
                &format!("{} tools", names.len()),
            ],
            settings,
        );
        let Some(choice) = choose_permission(
            ui,
            tr("perms.title"),
            subtitle,
            items,
            PermissionPage::Catalog { cursor },
        )
        .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == names.len() + 1 {
            let scopes = ["session", "process", "forever"];
            let entries = scopes
                .map(|scope| MenuItem {
                    label: tr(&format!("perms.scope_{scope}")),
                    hint: tr(&format!("perms.scope_{scope}_hint")),
                    value: String::new(),
                })
                .to_vec();
            if let Some(scope) = choose_permission(
                ui,
                tr("perms.allow_all_title"),
                String::new(),
                entries,
                PermissionPage::Scope,
            )
            .await
            .and_then(|i| scopes.get(i))
            {
                permissions.set_decision("*", "allow", scope)?;
                for name in &names {
                    permissions.set_decision(name, "allow", scope)?;
                }
            }
        } else if choice == names.len() + 2 {
            if confirm_delete(tr("perms.reset_q"), settings, ui).await {
                permissions.reset_all()?;
            }
        } else if let Some(name) = names.get(choice) {
            tool_detail_menu(name, permissions, settings, ui).await?;
        }
    }
}
