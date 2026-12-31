use crate::ui::{
    overlay::{Overlay, OverlayProperties},
    overlays::{CardDetails, ChoiceOverlay, ChoiceRequest},
    rendering::Renderable,
    text_layout::visible_width,
};
use crossterm::event::Event;
pub use necli_presentation::commands::menus::skills::*;

pub(super) struct SkillsCatalog {
    view: ChoiceOverlay,
    width: usize,
    footer: String,
    details: CardDetails,
}
impl SkillsCatalog {
    pub(super) fn new(request: ChoiceRequest, details: CardDetails) -> Self {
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
