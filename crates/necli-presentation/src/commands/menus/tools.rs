use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::{
    application::tools::service::ToolService, core::ports::settings::SettingsPort,
    localization::Localization,
};
use crate::{
    commands::definitions::contracts::{CardDecoration, CardDetails},
    text_layout::visible_width,
};
use serde_json::{json, Value};

pub fn tool_description(tool: &Map, localization: &Localization<'_>) -> String {
    let name = tool.get("name").and_then(Value::as_str).unwrap_or_default();
    let key = format!("tools.description.{name}");
    let localized = localization
        .t(&key, &Default::default())
        .unwrap_or_else(|_| key.clone());
    if localized == key {
        tool.get("description")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .into()
    } else {
        localized
    }
}
type Map = serde_json::Map<String, Value>;
pub struct Rows {
    pub tools: Vec<Map>,
    pub title: String,
    pub items: Vec<MenuItem>,
    pub details: CardDetails,
    pub width: usize,
}
pub fn rows(tools: &ToolService, settings: &dyn SettingsPort) -> Result<Rows, String> {
    let localization = Localization::new(settings);
    let tr = |key| {
        localization
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    };
    let catalog = tools.list_tools(true);
    let enabled = catalog
        .iter()
        .filter(|tool| tool["enabled"].as_bool().unwrap_or(false))
        .count();
    let (items, decorations): (Vec<_>, Vec<_>) = catalog
        .iter()
        .map(|tool| {
            let enabled = tool["enabled"].as_bool().unwrap_or(false);
            let icon = settings.get(
                if enabled {
                    "menu_icons.enabled"
                } else {
                    "menu_icons.disabled"
                },
                if enabled { "●" } else { "○" }.into(),
            );
            let role = if enabled { "success" } else { "muted" };
            (
                MenuItem {
                    label: tool["name"].as_str().unwrap_or_default().into(),
                    hint: tool_description(tool, &localization),
                    value: tr(if enabled {
                        "tools.enabled"
                    } else {
                        "tools.disabled"
                    }),
                },
                CardDecoration {
                    icon: icon.as_str().unwrap_or_default().into(),
                    icon_role: role,
                    badge_role: role,
                    ..Default::default()
                },
            )
        })
        .unzip();
    let facts = localization.t(
        "tools.count",
        json!({"enabled":enabled,"total":catalog.len()})
            .as_object()
            .unwrap(),
    )?;
    let subtitle = super::_style::facts_line(&[&tr("tools.hint"), &facts], settings);
    let title = tr("tools.title");
    let maxima = items
        .iter()
        .zip(&decorations)
        .fold([0; 4], |mut widths, (row, style)| {
            for (slot, content) in
                widths
                    .iter_mut()
                    .zip([&style.icon, &row.label, &row.hint, &row.value])
            {
                *slot = (*slot).max(visible_width(content));
            }
            widths
        });
    let width = (maxima.into_iter().sum::<usize>() + 20)
        .max(visible_width(&title) + 8)
        .max(32);
    Ok(Rows {
        tools: catalog,
        title,
        items,
        details: CardDetails {
            facts: vec![subtitle],
            decorations,
            ..Default::default()
        },
        width,
    })
}

pub fn toggle_tool(tools: &ToolService, tool: &Map) -> Result<(), String> {
    let name = tool["name"].as_str().ok_or("Expected tool name")?;
    tools.set_enabled(name, !tool["enabled"].as_bool().unwrap_or(false))?;
    Ok(())
}

pub async fn tools_interactive(
    tools: &ToolService,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    if let Some(result) = ui.open_tools_catalog(tools.clone()).await {
        return result;
    }
    let mut cursor = 0;
    loop {
        let rows = rows(tools, settings)?;
        let Some(choice) = ui
            .choose(
                rows.title,
                rows.details.facts.join("\n"),
                rows.items,
                cursor,
                true,
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        if let Some(tool) = rows.tools.get(choice) {
            toggle_tool(tools, tool)?;
        }
    }
}
