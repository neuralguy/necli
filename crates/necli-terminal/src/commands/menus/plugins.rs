use super::super::definitions::contracts::MenuItem;
use crate::ui::{
    overlay::{Overlay, OverlayProperties},
    overlays::{
        color_role, localize, symbol, CardDecoration, CardDetails, ChoiceOverlay, ChoiceRequest,
    },
    rendering::Renderable,
    text_layout::{clip_visible, visible_width},
};
use crossterm::event::Event;
use necli_presentation::commands::menus::plugins::PluginCatalog as Catalog;
pub use necli_presentation::commands::menus::plugins::{
    repository_url, PluginMenu, PluginReconnect, PluginSelection,
};
use ratatui::{
    style::{Color, Stylize},
    text::{Line, Span},
};
use std::cell::OnceCell;
use tokio::sync::oneshot;

pub(super) struct MarketplaceCard {
    view: ChoiceOverlay,
    width: usize,
    footer: String,
    catalog_return: Option<tokio::sync::watch::Receiver<()>>,
    returning: bool,
}
impl MarketplaceCard {
    pub(super) fn new(
        request: ChoiceRequest,
        catalog_return: tokio::sync::watch::Receiver<()>,
    ) -> Self {
        let width = request
            .items
            .iter()
            .map(|item| visible_width(&item.label) + visible_width(&item.hint) + 20)
            .max()
            .unwrap_or_default()
            .max(visible_width(&request.title) + 8)
            .max(32);
        let view = ChoiceOverlay::new_compact(request);
        Self {
            footer: format!("  {}", view.hint()),
            view,
            width,
            catalog_return: Some(catalog_return),
            returning: false,
        }
    }
}
impl Overlay for MarketplaceCard {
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
        Renderable::Styled(self.view.render_card_catalog(
            width,
            self.width,
            &CardDetails::default(),
        ))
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
        let handled = self.view.handle_key(key, event);
        self.returning = matches!(key, "escape" | "c-c") && self.view.is_finished();
        handled
    }
    fn take_catalog_handoff(&mut self) -> Option<tokio::sync::watch::Receiver<()>> {
        if self.returning {
            self.catalog_return.take()
        } else {
            None
        }
    }
}

pub struct PluginCatalog {
    catalog: Catalog,
    views: [ChoiceOverlay; 2],
    queries: [String; 2],
    width: usize,
    footer: [OnceCell<String>; 2],
    replace_text: Option<String>,
    response: Option<oneshot::Sender<PluginSelection>>,
    finished: bool,
}
impl std::ops::Deref for PluginCatalog {
    type Target = Catalog;
    fn deref(&self) -> &Catalog {
        &self.catalog
    }
}
impl From<Catalog> for PluginCatalog {
    fn from(mut catalog: Catalog) -> Self {
        let mut width = catalog
            .entries
            .iter()
            .flatten()
            .map(|row| {
                visible_width(&row.label)
                    + visible_width(&row.hint)
                    + visible_width(&row.value)
                    + 20
            })
            .max()
            .unwrap_or_default()
            .max(
                catalog
                    .titles
                    .iter()
                    .map(|t| visible_width(t))
                    .sum::<usize>()
                    + 18,
            )
            .max(32);
        let mut views = std::array::from_fn(|index| {
            let (response, _) = oneshot::channel();
            let mut view = ChoiceOverlay::new_compact(ChoiceRequest {
                title: catalog.titles[index].clone(),
                subtitle: String::new(),
                items: catalog.entries[index].clone(),
                selected: catalog.cursor[index],
                search: true,
                response,
            });
            view.retain_suffix(2);
            view
        });
        let extra = catalog
            .markets
            .iter()
            .zip(std::mem::take(&mut catalog.search))
            .map(|(column, fields)| format!("{column} {fields}"))
            .collect();
        views[0].extend_catalog_search(extra);
        for (row, name) in catalog.entries[0].iter().zip(&catalog.markets) {
            width = width.max(
                visible_width(&row.label)
                    + visible_width(&row.hint)
                    + visible_width(&row.value)
                    + visible_width(name)
                    + 22,
            );
        }
        Self {
            catalog,
            views,
            queries: Default::default(),
            width,
            footer: Default::default(),
            replace_text: None,
            response: None,
            finished: false,
        }
    }
}
impl PluginCatalog {
    pub fn new(
        tab: usize,
        cursor: [usize; 2],
        entries: [Vec<MenuItem>; 2],
        titles: [String; 2],
        actions: [String; 2],
    ) -> Self {
        Catalog::new(tab, cursor, entries, titles, actions).into()
    }
    pub fn attach(&mut self) -> oneshot::Receiver<PluginSelection> {
        let (response, receive) = oneshot::channel();
        self.response = Some(response);
        receive
    }
    pub fn query(&self) -> &str {
        &self.queries[self.tab]
    }
    pub fn visible_items(&self) -> Vec<&MenuItem> {
        self.views[self.tab]
            .displayed_indices()
            .iter()
            .map(|&i| &self.entries[self.tab][i])
            .collect()
    }
    pub fn selected_item(&self) -> Option<&MenuItem> {
        self.views[self.tab]
            .selected()
            .map(|i| &self.entries[self.tab][i])
    }
    fn finish(&mut self, action: PluginSelection) {
        self.finished = true;
        if let Some(response) = self.response.take() {
            let _ = response.send(action);
        }
    }
}
impl Overlay for PluginCatalog {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn hint_follows_body(&self) -> bool {
        true
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.views[self.tab].set_viewport(rows, cursor);
    }
    fn hint(&self) -> &str {
        self.footer[self.tab].get_or_init(|| {
            let settings = crate::ui::configuration::legacy_read::current_ui_settings();
            let mut hint = format!("  {}", self.views[self.tab].hint());
            if self.tab == 0 {
                hint.push_str(&symbol(settings.as_ref(), "symbols.separator", " · "));
                hint.push_str(&localize(settings.as_ref(), "plugin.toggle_hint"));
            }
            hint
        })
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let settings = crate::ui::configuration::legacy_read::current_ui_settings();
        let settings = settings.as_ref();
        let mut decorations = vec![CardDecoration::default(); self.entries[self.tab].len()];
        if let Some(last) = decorations.last_mut() {
            last.label_role = "action";
        }
        let details = CardDetails {
            decorations,
            ..Default::default()
        };
        let mut text = self.views[self.tab].render_catalog_columns(
            width,
            self.width,
            &details,
            if self.tab == 0 { &self.markets } else { &[] },
        );
        let width = usize::from(width).min(self.width).max(4);
        let muted = color_role(settings, "muted");
        let bg = color_role(settings, "bg_select").fg.unwrap_or(Color::Reset);
        let plain = color_role(settings, "fg_primary");
        let style = |n| {
            if n == self.tab {
                let ink = if n == 0 { muted } else { plain };
                ink.bg(bg).bold()
            } else {
                color_role(settings, "dim_text")
            }
        };
        let mut head = Line::from(Span::styled("╭─ ← ", muted));
        for (text, paint) in [
            (format!(" {} ", self.titles[0]), style(0)),
            ("  ".to_owned(), plain),
            (format!(" {} ", self.titles[1]), style(1)),
            (" → ".to_owned(), plain),
        ] {
            let room = width.saturating_sub(1 + visible_width(&head.to_string()));
            head.push_span(Span::styled(clip_visible(&text, room, ""), paint));
        }
        let rest = width.saturating_sub(1 + visible_width(&head.to_string()));
        head.push_span(Span::styled(format!("{}╮", "─".repeat(rest)), plain));
        text.lines[0] = head;
        Renderable::Styled(text)
    }
    fn on_text_changed(&mut self, text: &str) {
        let tab = self.tab;
        self.queries[tab] = text.into();
        self.views[tab].on_text_changed(text);
    }
    fn take_replacement_text(&mut self) -> Option<String> {
        self.replace_text.take()
    }
    fn take_reset_text(&mut self) -> bool {
        let tab = self.tab;
        let reset = self.views[tab].take_reset_text();
        if reset {
            self.queries[tab].clear();
        }
        reset
    }
    fn version(&self) -> Option<serde_json::Value> {
        Some(serde_json::json!([
            self.tab,
            self.views[self.tab].version()
        ]))
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if matches!(event, Some(Event::Key(key)) if key.modifiers.contains(crossterm::event::KeyModifiers::CONTROL) && matches!(key.code, crossterm::event::KeyCode::Char('c' | 'C')))
        {
            self.finish(PluginSelection::Cancel);
            return true;
        }
        let tab = self.tab;
        match key {
            "right" | "left" => {
                self.catalog.tab = 1 - tab;
                self.replace_text = Some(self.query().into());
            }
            "escape" if !self.query().is_empty() => return self.views[tab].handle_key(key, event),
            "escape" | "c-c" => self.finish(PluginSelection::Cancel),
            "enter" => {
                if let Some(index) = self.views[tab].selected() {
                    self.finish(self.select(index));
                }
            }
            "space" | " " if tab == 0 => {
                if let Some(index) = self.views[0]
                    .selected()
                    .filter(|&i| i < self.entries[0].len().saturating_sub(2))
                {
                    self.finish(PluginSelection::Toggle(index));
                }
            }
            _ => return self.views[tab].handle_key(key, event),
        }
        true
    }
}

#[cfg(test)]
mod marketplace_handoff_tests {
    use super::*;

    fn marketplace() -> (
        MarketplaceCard,
        tokio::sync::watch::Sender<()>,
        oneshot::Receiver<Option<usize>>,
    ) {
        let (owner, release) = tokio::sync::watch::channel(());
        let (response, answer) = oneshot::channel();
        let card = MarketplaceCard::new(
            ChoiceRequest {
                title: "Local fixture".into(),
                subtitle: String::new(),
                items: vec![MenuItem::label("Sample")],
                selected: 0,
                search: true,
                response,
            },
            release,
        );
        (card, owner, answer)
    }

    #[test]
    fn only_real_escape_hands_off_the_live_catalog() {
        let (mut card, owner, mut answer) = marketplace();
        card.on_text_changed("Sample");
        assert!(card.handle_key("escape", None));
        assert!(!card.is_finished());
        assert!(card.take_catalog_handoff().is_none());
        assert!(card.take_reset_text());
        card.on_text_changed("");
        assert!(card.handle_key("escape", None));
        assert!(card.is_finished());
        assert_eq!(answer.try_recv().unwrap(), None);
        let release = card
            .take_catalog_handoff()
            .expect("handoff before returning to catalog");
        assert!(!release.has_changed().unwrap());
        drop(owner);
        assert!(release.has_changed().is_err());
    }

    #[test]
    fn opening_an_entry_does_not_keep_the_catalog() {
        let (mut card, _owner, mut answer) = marketplace();
        assert!(card.handle_key("enter", None));
        assert_eq!(answer.try_recv().unwrap(), Some(0));
        assert!(card.take_catalog_handoff().is_none());
    }
}
