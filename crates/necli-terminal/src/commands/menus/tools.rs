use crate::{
    application::tools::service::ToolService,
    core::ports::settings::SettingsPort,
    ui::{
        overlay::{Overlay, OverlayProperties},
        overlays::{CardDetails, ChoiceOverlay, ChoiceRequest},
        rendering::Renderable,
    },
};
use crossterm::event::Event;
use necli_presentation::commands::menus::tools::{rows, toggle_tool};
pub use necli_presentation::commands::menus::tools::{tool_description, tools_interactive};
use serde_json::{json, Value};
use std::sync::Arc;
use tokio::sync::oneshot;

pub struct ToolsMenu {
    tools: ToolService,
    settings: Arc<dyn SettingsPort>,
    catalog: Vec<serde_json::Map<String, Value>>,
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
        toggle_tool(&self.tools, &self.catalog[index])?;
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
                    && !matches!(event,Some(Event::Key(key)) if key.modifiers.contains(crossterm::event::KeyModifiers::CONTROL)) =>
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
