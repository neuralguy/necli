use super::{
    _editor::editor_command,
    _style::{danger_confirm_delete, facts_line, list_card},
};
use crate::{
    application::{
        skills::service::SkillService,
        splitlines,
        workspace_context::{expand_user, resolve_non_strict},
    },
    core::{models::skills::SkillInfo, ports::settings::SettingsPort},
    interfaces::{
        cli::{
            commands::definitions::contracts::{CommandUi, MenuItem},
            ui::{
                overlay::{Overlay, OverlayProperties},
                overlays::{symbol, CardDecoration, CardDetails, ChoiceOverlay, ChoiceRequest},
                rendering::Renderable,
                text_layout::visible_width,
            },
        },
        shared::localization::Localization,
    },
};
use crossterm::event::Event;
use serde_json::json;
use std::path::Path;

fn text(settings: &dyn SettingsPort, key: &str, args: serde_json::Value) -> String {
    Localization::new(settings)
        .t(key, args.as_object().unwrap())
        .unwrap_or_else(|_| key.into())
}
fn item(label: String, hint: String, value: &str) -> MenuItem {
    MenuItem {
        label,
        hint,
        value: value.into(),
    }
}

/// Use the full viewport only for a populated skill catalog. The optional
/// action row and its directory contribute to width.
struct SkillsCatalog {
    view: ChoiceOverlay,
    width: usize,
    footer: String,
    details: CardDetails,
}
impl SkillsCatalog {
    fn new(request: ChoiceRequest, details: CardDetails) -> Self {
        let width = request
            .items
            .iter()
            .zip(&details.decorations)
            .filter(|(item, _)| !item.is_separator())
            .map(|(item, decoration)| {
                visible_width(&decoration.icon)
                    + visible_width(&item.label)
                    + visible_width(&item.hint)
                    + visible_width(&item.value)
                    + 20
            })
            .max()
            .unwrap_or_default()
            .max(visible_width(&request.title) + 8)
            .max(32)
            + 24;
        let view = ChoiceOverlay::new_compact(request);
        Self {
            footer: format!("  {}", view.hint()),
            view,
            width,
            details,
        }
    }
}
impl Overlay for SkillsCatalog {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn hint_follows_body(&self) -> bool {
        true
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn hint(&self) -> &str {
        &self.footer
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.view.set_viewport(rows, cursor)
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(
            self.view
                .render_card_catalog(width, self.width, &self.details),
        )
    }
    fn on_text_changed(&mut self, value: &str) {
        self.view.on_text_changed(value)
    }
    fn take_reset_text(&mut self) -> bool {
        self.view.take_reset_text()
    }
    fn is_finished(&self) -> bool {
        self.view.is_finished()
    }
    fn version(&self) -> Option<serde_json::Value> {
        self.view.version()
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        self.view.handle_key(key, event)
    }
}

pub async fn skill_detail_menu(
    mut skill: SkillInfo,
    service: &SkillService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| text(settings, key, json!({}));
    let mut cursor = 0;
    loop {
        let active = service.is_active(&skill.name);
        let (toggle, hint, status) = if active {
            (
                "skills.toggle_disable",
                "skills.toggle_hint_off",
                "skills.active",
            )
        } else {
            (
                "skills.toggle_enable",
                "skills.toggle_hint_on",
                "skills.inactive",
            )
        };
        let user_skill = service.is_user(&skill);
        let mut actions = vec![item(t(toggle), t(hint), "")];
        let mut decorations = vec![CardDecoration {
            icon: if active {
                symbol(settings, "menu_icons.disabled", "○")
            } else {
                symbol(settings, "menu_icons.enabled", "●")
            },
            icon_role: if active { "warning" } else { "success" },
            label_role: "action",
            ..Default::default()
        }];
        if user_skill {
            actions.extend([
                item(t("skills.edit"), editor_command(), ""),
                item(t("api.delete"), t("api.delete_permanent"), ""),
            ]);
            decorations.extend([
                CardDecoration {
                    icon: symbol(settings, "menu_icons.edit", "✎"),
                    icon_role: "dim_text",
                    label_role: "action",
                    ..Default::default()
                },
                CardDecoration {
                    icon: symbol(settings, "menu_icons.deny", "✗"),
                    icon_role: "error",
                    label_role: "action",
                    ..Default::default()
                },
            ]);
        }
        let path = skill.path.join("SKILL.md");
        let description = if skill.description.is_empty() {
            t("skills.no_description")
        } else {
            skill.description.clone()
        };
        let body: String = skill.body.chars().take(400).collect();
        let facts = [description, path.display().to_string()]
            .into_iter()
            .chain(
                splitlines(&body)
                    .into_iter()
                    .filter(|line| !line.trim().is_empty())
                    .take(6)
                    .map(str::to_owned),
            )
            .collect();
        let details = CardDetails {
            center_selection: false,
            status: t(status),
            status_role: if active { "success" } else { "muted" },
            facts,
            decorations,
        };
        let Some(choice) = list_card(ui, skill.name.clone(), actions, cursor, details, false).await
        else {
            return Ok(());
        };
        cursor = choice;
        match choice {
            0 => {
                if active {
                    service.deactivate(&skill.name)
                } else {
                    service.activate(&skill.name)?
                };
                return Ok(());
            }
            1 if user_skill => {
                ui.open_editor(path).await?;
                let Some(updated) = service.load(&skill.name)? else {
                    return Ok(());
                };
                skill = updated;
            }
            2 if user_skill => {
                let question = text(settings, "skills.delete_q", json!({"name": skill.name}));
                if danger_confirm_delete(question, settings, ui).await {
                    service.remove(&skill.name)?;
                    return Ok(());
                }
            }
            _ => return Ok(()),
        }
    }
}

pub async fn skill_create_interactive(
    service: &SkillService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| text(settings, key, json!({}));
    let Some(name) = ui
        .ask_text(format!("{}:", t("skills.field_name")), None)
        .await
        .filter(|value| !value.is_empty())
    else {
        return Ok(());
    };
    let Some(mut description) = ui
        .ask_text(format!("{}:", t("skills.field_description")), None)
        .await
    else {
        return Ok(());
    };
    if description.is_empty() {
        description = name.clone();
    }
    let created = service.create(
        &name,
        &description,
        &format!("# {name}\n\nSkill instructions here"),
    )?;
    ui.open_editor(created.path.join("SKILL.md")).await
}

pub async fn skills_interactive(
    service: &SkillService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let t = |key: &str| text(settings, key, json!({}));
    let directory = service.user_directory();
    let expanded = directory
        .to_str()
        .map(expand_user)
        .unwrap_or_else(|| directory.clone());
    let resolved = resolve_non_strict(&expanded).unwrap_or(expanded);
    let mut cursor = 0;
    loop {
        let summaries: Vec<_> = service
            .list()?
            .into_iter()
            .filter(|skill| {
                Path::new(&skill.path)
                    .parent()
                    .and_then(|parent| resolve_non_strict(parent).ok())
                    .as_ref()
                    == Some(&resolved)
            })
            .collect();
        let mut active = 0;
        let mut decorations = Vec::with_capacity(summaries.len() + 2);
        let mut items: Vec<_> = summaries
            .iter()
            .map(|skill| {
                let on = service.is_active(&skill.name);
                active += usize::from(on);
                let role = if on { "success" } else { "muted" };
                decorations.push(CardDecoration {
                    icon: if on {
                        symbol(settings, "menu_icons.enabled", "●")
                    } else {
                        symbol(settings, "menu_icons.disabled", "○")
                    },
                    icon_role: role,
                    badge_role: role,
                    ..Default::default()
                });
                let description = if skill.description.is_empty() {
                    "—"
                } else {
                    skill.description.as_str()
                };
                let status = t(if on {
                    "skills.active"
                } else {
                    "skills.inactive"
                });
                item(skill.name.clone(), description.into(), &status)
            })
            .collect();
        let subtitle = if summaries.is_empty() {
            text(settings, "skills.no_skills", json!({"dir": directory}))
        } else {
            facts_line(
                &[
                    &summaries.len().to_string(),
                    &format!("{} {}", active, t("skills.active")),
                ],
                settings,
            )
        };
        if !summaries.is_empty() {
            items.push(MenuItem::separator());
        }
        let create = items.len();
        items.push(item(
            t("skills.create"),
            if summaries.is_empty() {
                String::new()
            } else {
                directory.display().to_string()
            },
            "",
        ));
        let chosen = if summaries.is_empty() {
            ui.choose_compact(t("skills.title"), subtitle, items, 0, false)
                .await
        } else {
            decorations.extend([
                CardDecoration::default(),
                CardDecoration {
                    label_role: "action",
                    ..Default::default()
                },
            ]);
            let details = CardDetails {
                facts: vec![subtitle.clone()],
                decorations,
                ..Default::default()
            };
            ui.choose_local(
                t("skills.title"),
                subtitle,
                items,
                cursor.min(create),
                true,
                Box::new(move |request| Box::new(SkillsCatalog::new(request, details))),
            )
            .await
        };
        let Some(chosen) = chosen else {
            return Ok(());
        };
        cursor = chosen;
        if chosen == create {
            skill_create_interactive(service, settings, ui).await?;
        } else if let Some(summary) = summaries.get(chosen) {
            let Some(skill) = service.load(&summary.name)? else {
                return Ok(());
            };
            skill_detail_menu(skill, service, settings, ui).await?;
        }
    }
}
