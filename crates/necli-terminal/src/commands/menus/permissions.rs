use super::super::definitions::contracts::MenuItem;
use crate::{core::ports::settings::SettingsPort, interfaces::shared::localization::Localization};
pub use necli_presentation::commands::menus::permissions::permissions_interactive;
use serde_json::{json, Value};

use crate::interfaces::cli::ui::{
    configuration::legacy_read::current_ui_settings,
    menu::{cell, row_avail},
    overlay::{Overlay, OverlayProperties},
    overlays::{
        catalog_frame, color_role, menu_item_divider, menu_row, scroll_window, search_surface,
        symbol, ChoiceOverlay, ChoiceRequest,
    },
    rendering::Renderable,
    text_layout::{clip_visible, visible_width},
};
use crossterm::event::Event;
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};
use std::cell::Cell;

fn tr(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}

struct PermissionMenu {
    select: ChoiceOverlay,
    title: String,
    facts: String,
    items: Vec<MenuItem>,
    catalog: bool,
    state: String,
    query: String,
    cursor: Cell<usize>,
    rows: Cell<usize>,
    footer: String,
    search_footer: String,
}
impl PermissionMenu {
    fn new(request: ChoiceRequest, state: String, footer: String, search_footer: String) -> Self {
        let catalog = request.search;
        let (title, facts, items) = (
            request.title.clone(),
            request.subtitle.clone(),
            request.items.clone(),
        );
        Self {
            select: ChoiceOverlay::new_compact(request),
            title,
            facts,
            items,
            catalog,
            state,
            query: String::new(),
            cursor: Cell::new(0),
            rows: Cell::new(22),
            footer,
            search_footer,
        }
    }

    fn columns<'a>(&'a self, index: usize, settings: &dyn SettingsPort) -> (String, &'a str) {
        let item = &self.items[index];
        if item.is_separator() || !self.catalog {
            return (String::new(), &item.label);
        }
        let icon = match item.value.as_str() {
            "allow" => symbol(settings, "menu_icons.allow", "✓"),
            "deny" => symbol(settings, "menu_icons.deny", "✗"),
            "ask" => symbol(settings, "menu_icons.unknown", "·"),
            _ => {
                let (icon, label) = item.label.split_once(' ').unwrap_or(("", &item.label));
                return (icon.into(), label);
            }
        };
        (icon, &item.label)
    }

    fn decision_tone(settings: &dyn SettingsPort, state: &str) -> &'static str {
        match settings
            .get(&format!("menu_permission_roles.{state}"), Value::Null)
            .as_str()
        {
            Some("success") => "success",
            Some("error") => "error",
            Some("accent") => "accent",
            Some("warning") => "warning",
            Some("muted") => "muted",
            Some("dim_text" | "dim") => "dim_text",
            _ => match state {
                "allow" => "success",
                "deny" => "error",
                _ => "dim_text",
            },
        }
    }

    fn render_menu(&self, width: usize, settings: &dyn SettingsPort) -> Vec<Line<'static>> {
        let outer = if self.catalog {
            let from_items = self
                .items
                .iter()
                .enumerate()
                .map(|(i, item)| {
                    let (icon, label) = self.columns(i, settings);
                    [
                        icon.as_str(),
                        label,
                        item.hint.as_str(),
                        item.value.as_str(),
                    ]
                    .into_iter()
                    .map(visible_width)
                    .sum::<usize>()
                        + 20
                })
                .max()
                .unwrap_or_default();
            width.min(from_items.max(visible_width(&self.title) + 8).max(32) + 8)
        } else {
            width
        }
        .max(4);
        let width = outer.saturating_sub(if self.catalog { 4 } else { 0 });
        let height = self.rows.get().saturating_sub(3).max(3);
        let dim = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent");
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2) as usize;
        let indices = self.select.displayed_indices();
        let show_search = self.catalog || !self.query.is_empty();
        let mut lines = vec![];
        if !self.catalog {
            // Reserve the header until the clipped row count is known.
            lines.push(Line::default());
        }
        if !self.facts.is_empty() {
            lines.push(Line::styled(
                format!(
                    "  {}",
                    clip_visible(&self.facts, width.saturating_sub(5), "…")
                ),
                dim,
            ));
        }
        if !lines.is_empty() {
            lines.push(Line::default());
        }
        if show_search {
            lines.push(search_surface(
                &self.query,
                self.cursor.get(),
                &tr(settings, "menu.card_search"),
                width,
                settings,
            ));
            if self.catalog {
                lines.push(Line::default());
            }
        }
        if indices.is_empty() {
            lines.push(Line::styled(
                format!("  {}", tr(settings, "common.no_data")),
                dim,
            ));
        }
        let (mut icons, mut labels, mut badges) = (0, 1, 0);
        for &i in indices {
            if !self.items[i].is_separator() {
                let (icon, label) = self.columns(i, settings);
                icons = icons.max(visible_width(&icon));
                labels = labels.max(visible_width(label));
                badges = badges.max(visible_width(&self.items[i].value));
            }
        }
        let free = row_avail(width, &"x".repeat(icons), settings);
        let fixed = if badges > 0 { badges + 2 } else { 0 };
        let cap = (free / 2).max(24);
        let hint = free.saturating_sub(fixed + labels.min(cap) + 2);
        let hint = if hint >= 8 { hint } else { 0 };
        let labels = labels.min(
            free.saturating_sub(fixed + if hint > 0 { hint + 2 } else { 0 })
                .max(8),
        );
        let active = self.select.selected();
        let cursor = indices
            .iter()
            .position(|i| Some(*i) == active)
            .unwrap_or_default();
        let budget = if self.catalog {
            height.saturating_sub(2 + lines.len()).max(1)
        } else {
            let room = self.rows.get().max(4);
            if !self.facts.is_empty() && room.saturating_sub(lines.len()) < indices.len().min(5) {
                lines.remove(1);
            }
            room.saturating_sub(lines.len()).max(1)
        };
        let (first, last, above, below) = scroll_window(indices.len(), cursor, budget);
        if !self.catalog {
            let title = clip_visible(&self.title, width.saturating_sub(34).max(8), "…");
            let pickable = |i: &&usize| !self.items[**i].is_separator();
            let count = indices.iter().filter(pickable).count();
            let counter = if count >= 8 || above + below > 0 {
                let position = indices.iter().take(cursor + 1).filter(pickable).count();
                format!("{position}/{count}")
            } else {
                String::new()
            };
            let right = visible_width(&self.state)
                + counter.len()
                + 2 * usize::from(!self.state.is_empty() && !counter.is_empty());
            let of_title = indent + visible_width(&title);
            let fill = if right > 0 {
                width.saturating_sub(of_title + right + 1).max(2)
            } else {
                0
            };
            let mut header = Line::from(vec![
                Span::styled(format!("{}{title}", " ".repeat(indent)), accent.bold()),
                Span::raw(" ".repeat(fill)),
                Span::styled(
                    self.state.clone(),
                    color_role(
                        settings,
                        match Self::decision_tone(settings, &self.state) {
                            "error" => "muted",
                            role => role,
                        },
                    ),
                ),
            ]);
            if !counter.is_empty() {
                if !self.state.is_empty() {
                    header.push_span(Span::raw("  "));
                }
                header.push_span(Span::styled(counter, dim));
            }
            lines[0] = header;
        }
        let more = |n: usize, up: bool| {
            let glyph = symbol(
                settings,
                if up {
                    "symbols.input_tokens"
                } else {
                    "symbols.output_tokens"
                },
                if up { "↑" } else { "↓" },
            );
            let text = Localization::new(settings)
                .t("shell.more_lines", json!({"n":n}).as_object().unwrap())
                .unwrap_or_else(|_| format!("{n} more lines"));
            Line::styled(format!("    {glyph} {text}"), dim)
        };
        if above > 0 {
            lines.push(more(above, true));
        }
        for (pos, &i) in indices.iter().enumerate().take(last).skip(first) {
            let item = &self.items[i];
            if item.is_separator() {
                lines.push(menu_item_divider(item, pos, indices.len(), width, settings));
                continue;
            }
            let (icon, label) = self.columns(i, settings);
            let chosen = active == Some(i);
            let action = self.catalog && item.value.is_empty();
            let role = Self::decision_tone(settings, &item.value);
            let tone = color_role(settings, role);
            let mark_tone = if action && chosen {
                color_role(settings, "fg_primary")
            } else {
                tone
            };
            let badge_tone = if role == "error" { dim } else { tone };
            let mut cells = vec![];
            if icons > 0 {
                cells.push(Span::styled(
                    format!("{} ", cell(&icon, icons, "left")),
                    mark_tone,
                ));
            }
            cells.push(Span::styled(
                cell(label, labels, "left"),
                if action {
                    accent.bold()
                } else {
                    color_role(settings, "fg_primary")
                },
            ));
            if hint > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&item.hint, hint, "left")),
                    dim,
                ));
            }
            if badges > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&item.value, badges, "right")),
                    badge_tone,
                ));
            }
            lines.push(menu_row(cells, width, chosen, indent, settings));
        }
        if below > 0 {
            lines.push(more(below, false));
        }
        if self.catalog {
            catalog_frame(&self.title, "", lines, outer, height, settings)
        } else {
            lines
        }
    }
}
impl Overlay for PermissionMenu {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: self.catalog,
            restore_input_to_bottom: self.catalog,
            ..OverlayProperties::default()
        }
    }
    fn hint_follows_body(&self) -> bool {
        self.catalog
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn hint(&self) -> &str {
        if self.catalog {
            &self.search_footer
        } else if !self.query.is_empty() {
            self.search_footer.trim_start()
        } else {
            self.footer.trim_start()
        }
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.rows.set(rows);
        self.cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(
            self.render_menu(width.into(), current_ui_settings().as_ref()),
        ))
    }
    fn is_finished(&self) -> bool {
        self.select.is_finished()
    }
    fn version(&self) -> Option<Value> {
        Some(json!([
            self.select.version(),
            self.rows.get(),
            self.cursor.get(),
            self.query
        ]))
    }
    fn take_reset_text(&mut self) -> bool {
        self.select.take_reset_text()
    }
    fn on_text_changed(&mut self, text: &str) {
        self.query = text.into();
        self.select.on_text_changed(text);
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if key == "enter" && self.select.displayed_indices().is_empty() {
            return true;
        }
        self.select.handle_key(key, event)
    }
}

pub(super) fn render(
    request: ChoiceRequest,
    state: String,
    settings: &dyn SettingsPort,
) -> Box<dyn Overlay + Send> {
    let sep = symbol(settings, "symbols.separator", " · ");
    let hints =
        ["menu.card_select", "menu.card_confirm", "menu.card_cancel"].map(|s| tr(settings, s));
    let footer = format!("  {}", hints.join(&sep));
    let search = format!(
        "  {}{}{}",
        tr(settings, "menu.card_search"),
        sep,
        hints.join(&sep)
    );
    Box::new(PermissionMenu::new(request, state, footer, search))
}

#[cfg(test)]
mod detail_tests {
    use super::*;

    #[test]
    fn permission_header_tracks_selection_when_scrolling() {
        let (response, _answer) = tokio::sync::oneshot::channel();
        let mut menu = PermissionMenu::new(
            ChoiceRequest {
                title: "read".into(),
                subtitle: "Settings: read".into(),
                items: (1..=6).map(|i| MenuItem::label(i.to_string())).collect(),
                selected: 0,
                search: false,
                response,
            },
            "ask".into(),
            String::new(),
            String::new(),
        );
        let settings = current_ui_settings();
        menu.set_viewport(7, 0);
        let header = || menu.render_menu(54, settings.as_ref())[0].to_string();
        assert_eq!(header(), format!("  read{}ask  1/6", " ".repeat(39)));
        assert!(menu.handle_key("down", None));
        assert!(menu.render_menu(54, settings.as_ref())[0]
            .to_string()
            .ends_with("ask  2/6"));
        menu.set_viewport(20, 0);
        assert!(menu.render_menu(54, settings.as_ref())[0]
            .to_string()
            .ends_with("ask"));
    }
}
