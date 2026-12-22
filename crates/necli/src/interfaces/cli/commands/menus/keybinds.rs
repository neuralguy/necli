use super::super::definitions::contracts::{CommandUi, MenuItem, TextValidator};
use crate::{
    core::ports::settings::SettingsPort,
    interfaces::{
        cli::ui::{
            keybindings::{resolve_keybinds, DEFAULT_KEYBINDS},
            overlays::ChoiceOverlay,
        },
        shared::localization::Localization,
    },
};
use serde_json::{json, Value};
use std::sync::Arc;

pub(super) fn shortcut_items(
    settings: &dyn SettingsPort,
    overrides: &serde_json::Map<String, Value>,
) -> Vec<MenuItem> {
    let tr = |key: &str| crate::interfaces::cli::ui::overlays::localize(settings, key);
    DEFAULT_KEYBINDS
        .iter()
        .map(|&(name, default)| {
            let raw = overrides
                .get(name)
                .and_then(Value::as_str)
                .unwrap_or(default);
            MenuItem {
                label: tr(&format!("keybinds.{name}")),
                value: if matches!(raw, "" | "off") {
                    tr("keybinds.disabled")
                } else {
                    raw.into()
                },
                ..Default::default()
            }
        })
        .collect()
}

pub async fn keybinds_interactive(
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let localization = Localization::new(settings.as_ref());
    let tr = |key: &str| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let mut cursor = 0;
    loop {
        let overrides = settings.get("keybinds", json!({}));
        let mut overrides = overrides.as_object().cloned().unwrap_or_default();
        let mut items = shortcut_items(settings.as_ref(), &overrides);
        items.push(MenuItem::separator());
        items.push(MenuItem::label(tr("keybinds.reset")));
        let Some(i) = ui
            .choose_compact(
                tr("keybinds.title"),
                tr("keybinds.scope"),
                items,
                cursor,
                false,
            )
            .await
        else {
            return Ok(());
        };
        cursor = i;
        if i == DEFAULT_KEYBINDS.len() + 1 {
            let settings_for_menu = settings.clone();
            if ui
                .choose_local(
                    tr("keybinds.reset_confirm"),
                    String::new(),
                    vec![
                        MenuItem::label(tr("common.yes")),
                        MenuItem::label(tr("common.no")),
                    ],
                    0,
                    false,
                    Box::new(move |request| {
                        Box::new(ChoiceOverlay::direct_select(
                            request,
                            settings_for_menu.as_ref(),
                        ))
                    }),
                )
                .await
                == Some(0)
            {
                settings.set_value("keybinds", json!({}))?;
            }
            continue;
        }
        let Some(&(action, default)) = DEFAULT_KEYBINDS.get(i) else {
            continue;
        };
        let owner = settings.clone();
        let old = overrides.clone();
        let validator: TextValidator = Arc::new(move |raw| {
            let mut candidate = old.clone();
            let value = raw.trim().to_lowercase();
            if value.is_empty() {
                candidate.remove(action);
            } else {
                candidate.insert(action.into(), value.into());
            }
            let invalid = resolve_keybinds(&Value::Object(candidate)).err()?;
            let localization = Localization::new(owner.as_ref());
            let other = if DEFAULT_KEYBINDS
                .iter()
                .any(|(name, _)| *name == invalid.action)
            {
                localization
                    .t(&format!("keybinds.{}", invalid.action), &Default::default())
                    .unwrap_or(invalid.action)
            } else {
                invalid.action
            };
            Some(
                localization
                    .t(
                        &format!("keybinds.error_{}", invalid.reason),
                        json!({"action":other}).as_object().unwrap(),
                    )
                    .unwrap_or_else(|_| invalid.reason.into()),
            )
        });
        let name = tr(&format!("keybinds.{action}"));
        let current = overrides
            .get(action)
            .and_then(Value::as_str)
            .unwrap_or(default);
        let label = localization.t(
            "keybinds.edit",
            json!({"action":name,"current":current})
                .as_object()
                .unwrap(),
        )?;
        let Some(raw) = ui.ask_text(label, Some(validator)).await else {
            continue;
        };
        let value = raw.trim().to_lowercase();
        if !value.is_empty() && value != default {
            overrides.insert(action.into(), value.into());
        } else {
            overrides.remove(action);
        }
        settings.set_value("keybinds", Value::Object(overrides))?;
    }
}
