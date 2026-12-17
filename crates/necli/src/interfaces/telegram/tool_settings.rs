use super::{
    commands::MenuResult,
    settings_panel::{action, layout, Button, SettingsPanel},
};
use crate::core::ports::frontend_settings::PermissionSettings;
use futures::future::BoxFuture;
use std::sync::Arc;
type Screen = BoxFuture<'static, MenuResult>;
pub fn show_tools(p: SettingsPanel, page: usize) -> Screen {
    let mut buttons = vec![];
    for tool in p.services.tools.list_tools(true) {
        let name = tool["name"].as_str().unwrap_or_default().to_owned();
        let label = format!(
            "🛠 {name}: {}",
            p.status(tool["enabled"].as_bool().unwrap_or_default())
        );
        buttons.push((
            label,
            action(move |p| {
                let status = p.status(p.services.tools.is_enabled(&name));
                let detail = tool["description"].as_str().unwrap_or_default().to_owned();
                let title = name.clone();
                let toggle = action(move |p| async move {
                    let service = &p.services.tools;
                    service.set_enabled(&name, !service.is_enabled(&name))?;
                    show_tools(p, page).await
                });
                p.show(
                    title.clone(),
                    vec![(format!("⚙ {title}: {status}"), toggle)],
                    action(move |p| show_tools(p, page)),
                    detail,
                    0,
                    None,
                )
            }),
        ));
    }
    p.show(
        p.t("tools.title"),
        buttons,
        "menu:settings".into(),
        p.t("tgm.tools_guide"),
        page,
        Some(layout(show_tools)),
    )
}
fn permissions(p: &SettingsPanel) -> MenuResult<Arc<dyn PermissionSettings>> {
    p.services
        .permissions
        .clone()
        .ok_or_else(|| "Permission service is not configured".into())
}
fn permission_detail(p: SettingsPanel, page: usize, name: String) -> Screen {
    Box::pin(async move {
        let service = permissions(&p)?;
        let mut buttons: Vec<Button> = vec![];
        for (decision, scope) in [
            ("allow", "session"),
            ("allow", "process"),
            ("allow", "forever"),
            ("deny", "session"),
            ("deny", "forever"),
        ] {
            let name = name.clone();
            buttons.push((
                format!("🔐 {}", p.t(&format!("perms.{decision}_{scope}_long"))),
                action(move |p| async move {
                    permissions(&p)?.set_decision(&name, decision, scope)?;
                    permission_detail(p, page, name).await
                }),
            ));
        }
        let tool = name.clone();
        buttons.push((
            p.t("perms.reset_one"),
            action(move |p| async move {
                permissions(&p)?.reset_tool(&tool)?;
                permission_detail(p, page, tool).await
            }),
        ));
        let mut status = service.get_decision(&name);
        if let Some(scope) = service.get_scope(&name) {
            status.push_str(&format!(" · {}", p.t(&format!("perms.scope.{scope}"))));
        }
        p.show(
            name,
            buttons,
            action(move |p| show_permissions(p, page)),
            status,
            0,
            None,
        )
        .await
    })
}
pub fn show_permissions(p: SettingsPanel, page: usize) -> Screen {
    Box::pin(async move {
        let service = permissions(&p)?;
        let names = p
            .services
            .tools
            .list_tools(false)
            .into_iter()
            .filter_map(|tool| tool["name"].as_str().map(str::to_owned))
            .filter(|s| !matches!(s.as_str(), "finish" | "compress_history" | "poll"))
            .collect::<Vec<_>>();
        let all = names.clone();
        let scopes = action(move |p| {
            let buttons = ["session", "process", "forever"]
                .into_iter()
                .map(|scope| {
                    let names = all.clone();
                    (
                        format!("🔐 {}", p.t(&format!("perms.scope_{scope}"))),
                        action(move |p| async move {
                            let service = permissions(&p)?;
                            for name in std::iter::once("*").chain(names.iter().map(String::as_str))
                            {
                                service.set_decision(name, "allow", scope)?;
                            }
                            show_permissions(p, page).await
                        }),
                    )
                })
                .collect();
            p.view(
                p.t("perms.allow_all_title"),
                buttons,
                action(move |p| show_permissions(p, page)),
            )
        });
        let reset = action(move |p| {
            let reset = action(move |p| async move {
                permissions(&p)?.reset_all()?;
                show_permissions(p, page).await
            });
            p.confirm(
                p.t("perms.reset_q"),
                reset,
                action(move |p| show_permissions(p, page)),
            )
        });
        let mut buttons = vec![
            (p.t("perms.allow_all"), scopes),
            (p.t("perms.reset_all"), reset),
        ];
        for name in names {
            buttons.push((
                format!("🔐 {name}: {}", service.get_decision(&name)),
                action(move |p| permission_detail(p, page, name)),
            ));
        }
        p.show(
            p.t("perms.title"),
            buttons,
            "menu:settings".into(),
            p.t("tgm.permissions_guide"),
            page,
            Some(layout(show_permissions)),
        )
        .await
    })
}
