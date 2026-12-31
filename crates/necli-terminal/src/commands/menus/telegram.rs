use super::super::definitions::contracts::{LiveCard, MenuItem};
use crate::ui::{
    overlay::{Overlay, OverlayProperties},
    overlays::{ChoiceOverlay, ChoiceRequest},
    rendering::Renderable,
};
use crossterm::event::Event;
pub use necli_telegram_bridge::pool_menu::*;

pub(super) struct LiveCatalog {
    card: LiveCard,
    view: ChoiceOverlay,
}

impl LiveCatalog {
    pub(super) fn new(card: LiveCard, mut request: ChoiceRequest) -> Self {
        let details = card(&request.subtitle, &request.items);
        request.subtitle.clear();
        let view = ChoiceOverlay::detailed_card(request, details);
        Self { card, view }
    }
}

impl Overlay for LiveCatalog {
    fn render(&self, width: u16) -> Renderable<'_> {
        self.view.render(width)
    }
    fn properties(&self) -> OverlayProperties {
        self.view.properties()
    }
    fn inline_text(&self) -> bool {
        self.view.inline_text()
    }
    fn hint(&self) -> &str {
        self.view.hint()
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        self.view.handle_key(key, event)
    }
    fn on_text_changed(&mut self, text: &str) {
        self.view.on_text_changed(text);
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.view.set_viewport(rows, cursor);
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
    fn replace_catalog(
        &mut self,
        title: &str,
        subtitle: String,
        items: Vec<MenuItem>,
        remap: Vec<Option<usize>>,
    ) -> bool {
        let details = (self.card)(&subtitle, &items);
        if !self
            .view
            .replace_catalog(title, String::new(), items, remap)
        {
            return false;
        }
        self.view.set_card_details(details);
        true
    }
}
