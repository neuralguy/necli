use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::interfaces::cli::ui::text_layout::visible_width;
use crate::{
    application::tools::service::ToolService, core::ports::settings::SettingsPort,
    interfaces::shared::localization::Localization,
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
struct Rows {
    tools: Vec<Map>,
    title: String,
    items: Vec<MenuItem>,
    details: CardDetails,
    width: usize,
}
fn rows(tools: &ToolService, settings: &dyn SettingsPort) -> Result<Rows, String> {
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

use crate::interfaces::cli::ui::{
    overlay::{Overlay, OverlayProperties},
    overlays::{CardDecoration, CardDetails, ChoiceOverlay, ChoiceRequest},
    rendering::Renderable,
};
use crossterm::event::Event;
use std::sync::Arc;
use tokio::sync::oneshot;

pub struct ToolsMenu {
    tools: ToolService,
    settings: Arc<dyn SettingsPort>,
    catalog: Vec<Map>,
    preferred_width: usize,
    details: CardDetails,
    footer: String,
    choice: ChoiceOverlay,
    finished: bool,
    revision: u64,
    response: Option<oneshot::Sender<Result<(), String>>>,
}
impl ToolsMenu {
    pub fn new(
        tools: ToolService,
        settings: Arc<dyn SettingsPort>,
    ) -> Result<(Self, oneshot::Receiver<Result<(), String>>), String> {
        let rows = rows(&tools, settings.as_ref())?;
        let (unused, _) = oneshot::channel();
        let choice = ChoiceOverlay::new_compact(ChoiceRequest {
            title: rows.title,
            subtitle: String::new(),
            items: rows.items,
            selected: 0,
            search: true,
            response: unused,
        });
        let footer = format!("  {}", choice.hint());
        let (response, receive) = oneshot::channel();
        Ok((
            Self {
                tools,
                settings,
                catalog: rows.tools,
                preferred_width: rows.width,
                details: rows.details,
                footer,
                choice,
                finished: false,
                revision: 0,
                response: Some(response),
            },
            receive,
        ))
    }
    fn finish(&mut self, result: Result<(), String>) {
        self.finished = true;
        if let Some(response) = self.response.take() {
            let _ = response.send(result);
        }
    }
    fn toggle(&mut self, index: usize) -> Result<(), String> {
        let tool = &self.catalog[index];
        let name = tool["name"].as_str().ok_or("Expected tool name")?;
        self.tools
            .set_enabled(name, !tool["enabled"].as_bool().unwrap_or(false))?;
        let rows = rows(&self.tools, self.settings.as_ref())?;
        if !self.choice.refresh_card_rows(rows.items) {
            return Err("Tool catalog changed during selection".into());
        }
        self.catalog = rows.tools;
        self.preferred_width = rows.width;
        self.details = rows.details;
        self.revision = self.revision.wrapping_add(1);
        Ok(())
    }
}
impl Overlay for ToolsMenu {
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
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(self.choice.render_card_catalog(
            width,
            self.preferred_width,
            &self.details,
        ))
    }
    fn hint(&self) -> &str {
        &self.footer
    }
    fn inline_text(&self) -> bool {
        self.choice.inline_text()
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.choice.set_viewport(rows, cursor);
    }
    fn on_text_changed(&mut self, text: &str) {
        self.choice.on_text_changed(text);
    }
    fn take_reset_text(&mut self) -> bool {
        self.choice.take_reset_text()
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn version(&self) -> Option<Value> {
        self.choice
            .version()
            .map(|choice| json!([self.revision, choice]))
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        match key {
            "enter" => {
                if let Some(index) = self.choice.selected() {
                    if let Err(error) = self.toggle(index) {
                        self.finish(Err(error));
                    }
                }
                true
            }
            "escape"
                if self.choice.has_filter()
                    && !matches!(
                        event,
                        Some(Event::Key(key)) if key.modifiers.contains(crossterm::event::KeyModifiers::CONTROL)
                    ) =>
            {
                self.choice.handle_key(key, event)
            }
            "escape" | "c-c" => {
                self.finish(Ok(()));
                true
            }
            _ => self.choice.handle_key(key, event),
        }
    }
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
            let name = tool["name"].as_str().ok_or("Expected tool name")?;
            tools.set_enabled(name, !tool["enabled"].as_bool().unwrap_or(false))?;
        }
    }
}
