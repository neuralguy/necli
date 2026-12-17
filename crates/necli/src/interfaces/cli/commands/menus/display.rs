use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::{
    application::tools::service::ToolService,
    core::ports::{
        frontend_settings::{DisplaySettings, DEFAULT_DIFF_MODE},
        settings::SettingsPort,
    },
    interfaces::shared::localization::Localization,
};
use serde_json::Value;

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
async fn choose_mode(
    compact: bool,
    settings: &dyn SettingsPort,
    display: &dyn DisplaySettings,
    tools: &ToolService,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let mut blocks = tools
        .list_tools(false)
        .iter()
        .filter_map(|tool| tool.get("name").and_then(Value::as_str).map(str::to_owned))
        .collect::<Vec<_>>();
    blocks.push("reasoning".into());
    let mut selected = display.get_full_blocks(compact);
    if selected.contains("*") {
        selected = blocks.iter().cloned().collect();
    }
    let mut cursor = 0;
    loop {
        let mut items: Vec<_> = blocks
            .iter()
            .map(|name| {
                let on = selected.contains(name);
                MenuItem {
                    label: name.clone(),
                    value: settings
                        .get(
                            if on {
                                "menu_icons.enabled"
                            } else {
                                "menu_icons.disabled"
                            },
                            if on { "●" } else { "○" }.into(),
                        )
                        .as_str()
                        .unwrap_or_default()
                        .into(),
                    ..Default::default()
                }
            })
            .collect();
        items.push(MenuItem::label(tr(settings, "common.done")));
        let title = tr(
            settings,
            if compact {
                "display.compact"
            } else {
                "display.full"
            },
        );
        let facts = format!(
            "{} · {}/{}",
            tr(settings, "display.choose"),
            blocks
                .iter()
                .filter(|name| selected.contains(*name))
                .count(),
            blocks.len()
        );
        let Some(n) = ui.choose_compact(title, facts, items, cursor, true).await else {
            return Ok(());
        };
        let Some(name) = blocks.get(n) else {
            return Ok(());
        };
        cursor = n;
        if !selected.remove(name) {
            selected.insert(name.clone());
        }
        display.set_full_blocks(compact, selected.clone())?;
    }
}
pub async fn full_blocks_interactive(
    settings: &dyn SettingsPort,
    display: &dyn DisplaySettings,
    tools: &ToolService,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let mut cursor = 0;
    loop {
        let items = [(true, "display.compact"), (false, "display.full")]
            .into_iter()
            .map(|(compact, key)| {
                let blocks = display.get_full_blocks(compact);
                MenuItem {
                    label: tr(settings, key),
                    value: if blocks.contains("*") {
                        tr(settings, "display.all")
                    } else {
                        blocks.len().to_string()
                    },
                    ..Default::default()
                }
            })
            .collect();
        let Some(choice) = ui
            .choose_compact(
                tr(settings, "display.title"),
                String::new(),
                items,
                cursor,
                false,
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        choose_mode(choice == 0, settings, display, tools, ui).await?;
    }
}
pub async fn patch_diff_interactive(
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let mut cursor = 0;
    loop {
        let inline = settings.get("diff.mode", DEFAULT_DIFF_MODE.into()).as_str() == Some("inline");
        let underline = settings
            .get("diff.underline", true.into())
            .as_bool()
            .unwrap_or(true);
        let items = [
            (
                "display.diff_layout",
                if inline {
                    "display.diff_inline"
                } else {
                    "display.diff_side_by_side"
                },
            ),
            (
                "display.diff_underline",
                if underline {
                    "display.diff_underline_on"
                } else {
                    "display.diff_underline_off"
                },
            ),
        ]
        .into_iter()
        .map(|(name, value)| MenuItem {
            label: tr(settings, name),
            value: tr(settings, value),
            ..Default::default()
        })
        .collect();
        let Some(choice) = ui
            .choose_compact(
                tr(settings, "display.patch_diff"),
                String::new(),
                items,
                cursor,
                false,
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == 0 {
            settings.set_value(
                "diff.mode",
                if inline { "side_by_side" } else { "inline" }.into(),
            )?;
        } else {
            settings.set_value("diff.underline", (!underline).into())?;
        }
    }
}
