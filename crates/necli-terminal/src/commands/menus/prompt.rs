use super::super::definitions::contracts::{CommandUi, MenuItem, TextValidator};
use super::_style::{confirm_delete, facts_line};
use crate::{
    core::{
        models::prompts::UserPrompt,
        ports::{
            settings::SettingsPort,
            user_prompts::{PromptAction, UserPromptRepository},
        },
    },
    interfaces::{
        cli::ui::{
            overlays::{symbol, CardDecoration, CardDetails},
            text_layout::clip_visible,
        },
        shared::localization::Localization,
    },
};
use serde_json::json;
use std::sync::Arc;

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
pub fn prompt_name_error(
    name: &str,
    repository: &dyn UserPromptRepository,
    settings: &dyn SettingsPort,
) -> Option<String> {
    let name = name.trim();
    if name.is_empty() || matches!(name, "." | "..") || name.contains(['/', '\\', '\0', '\n', '\r'])
    {
        return Some(tr(settings, "prompt.name_invalid"));
    }
    match repository.list_user_prompts() {
        Ok(prompts) if prompts.iter().any(|prompt| prompt.name == name) => {
            Some(tr(settings, "prompt.name_exists"))
        }
        Ok(_) => None,
        Err(error) => Some(error),
    }
}
fn prompt_item(prompt: &UserPrompt, settings: &dyn SettingsPort) -> MenuItem {
    let hint = prompt.text.lines().next().map_or_else(
        || tr(settings, "prompt.empty"),
        |line| clip_visible(line, 100, "…"),
    );
    MenuItem {
        label: prompt.name.clone(),
        hint: String::new(),
        value: hint,
    }
}

async fn edit_prompt_text(ui: &dyn CommandUi, initial: &str) -> Result<Option<String>, String> {
    let path = tempfile::Builder::new()
        .suffix(".md")
        .tempfile()
        .map_err(|error| error.to_string())?
        .into_temp_path();
    std::fs::write(&path, initial).map_err(|error| error.to_string())?;
    ui.open_editor(path.to_path_buf()).await?;
    let text = std::fs::read_to_string(&path).map_err(|error| error.to_string())?;
    Ok((text.trim() != initial).then_some(text))
}

pub async fn prompt_action(
    prompt: &UserPrompt,
    active: &str,
    repository: &dyn UserPromptRepository,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let apply = |action: PromptAction<'_>| -> Result<(), String> {
        if repository.apply_if_unchanged(prompt, action)? {
            Ok(())
        } else {
            Err(tr(settings, "prompt.changed"))
        }
    };
    let active = prompt.name == active;
    let mut cursor = 0;
    let mut preview = prompt
        .text
        .lines()
        .take(5)
        .map(str::to_owned)
        .collect::<Vec<_>>();
    if preview.is_empty() {
        preview.push(tr(settings, "prompt.empty"));
    }
    let actions = [
        ("prompt.select", "prompt.select_hint"),
        ("prompt.edit", "prompt.edit_hint"),
        ("prompt.delete", "prompt.delete_hint"),
    ];
    let offset = usize::from(active);
    loop {
        let items = actions[offset..]
            .iter()
            .map(|(label, hint)| MenuItem {
                label: tr(settings, label),
                hint: tr(settings, hint),
                value: String::new(),
            })
            .collect();
        let details = CardDetails {
            status: if active {
                tr(settings, "prompt.active")
            } else {
                String::new()
            },
            facts: preview.clone(),
            decorations: vec![
                CardDecoration {
                    label_role: "action",
                    ..Default::default()
                };
                actions.len() - offset
            ],
            ..Default::default()
        };
        let Some(choice) =
            super::_style::list_card(ui, prompt.name.clone(), items, cursor, details, false).await
        else {
            return Ok(());
        };
        cursor = choice;
        match choice + offset {
            0 => {
                apply(PromptAction::Select)?;
                return Ok(());
            }
            1 => {
                if let Some(text) = edit_prompt_text(ui, &prompt.text).await? {
                    apply(PromptAction::Update(&text))?;
                }
                return Ok(());
            }
            2 => {
                let question = Localization::new(settings).t(
                    "prompt.delete_q",
                    json!({"name":prompt.name}).as_object().unwrap(),
                )?;
                if confirm_delete(question, settings, ui).await {
                    apply(PromptAction::Delete)?;
                    return Ok(());
                }
            }
            _ => return Ok(()),
        }
    }
}
pub async fn create_prompt_interactive(
    settings: Arc<dyn SettingsPort>,
    repository: Arc<dyn UserPromptRepository>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let validate_settings = settings.clone();
    let validate_repo = repository.clone();
    let validator: TextValidator = Arc::new(move |input| {
        prompt_name_error(input, validate_repo.as_ref(), validate_settings.as_ref())
    });
    let Some(name) = ui
        .ask_text(
            format!("{}:", tr(settings.as_ref(), "prompt.name")),
            Some(validator),
        )
        .await
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    if let Some(text) = edit_prompt_text(ui, "").await? {
        repository.create_user_prompt(&name, &text)?;
    }
    Ok(())
}

pub async fn prompt_interactive(
    settings: Arc<dyn SettingsPort>,
    repository: Arc<dyn UserPromptRepository>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let mut cursor = 0;
    loop {
        let prompts = repository.list_user_prompts()?;
        let active = repository
            .get_active_user_prompt()?
            .map(|prompt| prompt.name)
            .unwrap_or_default();
        let enabled = settings
            .get("user_prompt_enabled", true.into())
            .as_bool()
            .unwrap_or(true);
        let mut items = vec![MenuItem {
            label: tr(
                settings.as_ref(),
                if enabled {
                    "prompt.disable"
                } else {
                    "prompt.enable"
                },
            ),
            hint: tr(settings.as_ref(), "prompt.toggle_hint"),
            value: String::new(),
        }];
        items.extend(
            prompts
                .iter()
                .map(|prompt| prompt_item(prompt, settings.as_ref())),
        );
        // The separator is presentation only; it is skipped by navigation.
        // Keep the create action distinct even when there are no saved prompts.
        items.push(MenuItem::separator());
        let create_index = items.len();
        items.push(MenuItem {
            label: tr(settings.as_ref(), "prompt.create"),
            hint: tr(settings.as_ref(), "prompt.create_hint"),
            value: String::new(),
        });
        let facts = facts_line(
            &[
                &tr(settings.as_ref(), "prompt.saved"),
                &prompts.len().to_string(),
            ],
            settings.as_ref(),
        );
        let mark = |key, fallback, icon_role| CardDecoration {
            icon: symbol(settings.as_ref(), key, fallback),
            icon_role,
            ..Default::default()
        };
        let mut decorations = vec![if enabled {
            mark("menu_icons.enabled", "●", "success")
        } else {
            mark("menu_icons.disabled", "○", "muted")
        }];
        decorations.extend(prompts.iter().map(|prompt| {
            if prompt.name == active {
                mark("menu_icons.enabled", "●", "success")
            } else {
                mark("menu_icons.unknown", "○", "dim_text")
            }
        }));
        let details = CardDetails {
            facts: vec![facts],
            decorations,
            ..Default::default()
        };
        let selected = cursor + usize::from(cursor >= create_index - 1);
        let Some(choice) = ui
            .detailed_card(
                tr(settings.as_ref(), "prompt.title"),
                String::new(),
                items,
                selected.min(create_index),
                details,
            )
            .await
        else {
            return Ok(());
        };
        // The source's divider_before is visual only. A newly created item
        // occupies the old action index; keep focus on that logical index,
        // not on the raw row after the separator.
        cursor = choice.saturating_sub(usize::from(choice == create_index));
        let result = if choice == 0 {
            settings.set_value("user_prompt_enabled", (!enabled).into())
        } else if choice == create_index {
            create_prompt_interactive(settings.clone(), repository.clone(), ui).await
        } else if let Some(prompt) = prompts.get(choice - 1) {
            prompt_action(prompt, &active, repository.as_ref(), settings.as_ref(), ui).await
        } else {
            continue;
        };

        if let Err(error) = result {
            super::_style::menu_error(ui, settings.as_ref(), error).await;
        }
    }
}
