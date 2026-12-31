use super::{
    commands::MenuResult,
    settings_panel::{action, layout, SettingsPanel},
};
use crate::application::skills::service::SkillService;
use futures::future::BoxFuture;
use serde_json::json;
use std::sync::Arc;
type Screen = BoxFuture<'static, MenuResult>;

pub(super) fn skills(p: &SettingsPanel) -> MenuResult<Arc<SkillService>> {
    p.services
        .runtime
        .agent_run()
        .context()
        .lock()
        .skills
        .clone()
        .ok_or_else(|| "Skill service is not configured".into())
}
async fn save(mut p: SettingsPanel, page: usize, name: String, editing: bool) -> MenuResult {
    let service = skills(&p)?;
    let Some(description) = p
        .ask(&p.t("skills.field_description"), false, false)
        .await?
    else {
        return Ok(());
    };
    let Some(body) = p
        .ask(&p.t("tgm.settings_instructions"), false, false)
        .await?
    else {
        return Ok(());
    };
    let current = service.load(&name)?;
    if (editing && current.as_ref().is_none_or(|s| !service.is_user(s)))
        || (!editing && current.is_some())
    {
        return Err(name);
    }
    let skill = service.create(
        &name,
        if description.is_empty() {
            &name
        } else {
            &description
        },
        &body,
    )?;
    if editing && service.is_active(&skill.name) {
        service.activate(&skill.name)?;
    }
    detail(p, page, skill.name).await
}
fn detail(p: SettingsPanel, page: usize, name: String) -> Screen {
    Box::pin(async move {
        let service = skills(&p)?;
        let Some(skill) = service.load(&name)? else {
            return show_skills(p, page).await;
        };
        let label = p.t(if service.is_active(&name) {
            "skills.toggle_disable"
        } else {
            "skills.toggle_enable"
        });
        let current = name.clone();
        let mut buttons = vec![(
            format!("⚙ {label}"),
            action(move |p| async move {
                let s = skills(&p)?;
                if s.is_active(&current) {
                    s.deactivate(&current)
                } else {
                    s.activate(&current)?;
                }
                detail(p, page, current).await
            }),
        )];
        if service.is_user(&skill) {
            let edit = name.clone();
            buttons.push((
                format!("✏ {}", p.t("presets.edit")),
                action(move |p| save(p, page, edit, true)),
            ));
            let remove = name.clone();
            buttons.push((
                format!("🗑 {}", p.t("api.delete")),
                action(move |p| {
                    let reopen = remove.clone();
                    p.confirm(
                        p.tr("skills.delete_q", json!({"name":remove})),
                        action(move |p| async move {
                            skills(&p)?.remove(&remove)?;
                            show_skills(p, page).await
                        }),
                        action(move |p| detail(p, page, reopen)),
                    )
                }),
            ));
        }
        p.show(
            name,
            buttons,
            action(move |p| show_skills(p, page)),
            format!("{}\n\n{}", skill.description, skill.body),
            0,
            None,
        )
        .await
    })
}
pub fn show_skills(p: SettingsPanel, page: usize) -> Screen {
    Box::pin(async move {
        let service = skills(&p)?;
        let mut buttons = vec![(
            p.t("skills.create"),
            action(move |mut p| async move {
                let Some(name) = p
                    .ask(&p.t("skills.field_name"), false, false)
                    .await?
                    .filter(|s| !s.is_empty())
                else {
                    return Ok(());
                };
                if skills(&p)?.load(&name)?.is_some() {
                    return Err(name);
                }
                save(p, page, name, false).await
            }),
        )];
        for skill in service.list()? {
            let name = skill.name;
            buttons.push((
                format!("📚 {name}: {}", p.status(service.is_active(&name))),
                action(move |p| detail(p, page, name)),
            ));
        }
        p.show(
            p.t("skills.title"),
            buttons,
            "menu:settings".into(),
            p.t("tgm.skills_guide"),
            page,
            Some(layout(show_skills)),
        )
        .await
    })
}
