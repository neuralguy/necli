use crate::{
    core::ports::settings::SettingsPort,
    ui::{
        menu::cell,
        overlay::Overlay,
        overlays::{catalog_frame, color_role, localize, menu_row, symbol, ChoiceRequest},
        rendering::Renderable,
        text_layout::{visible_width, wrap_visible},
    },
};
use crossterm::event::{Event, KeyCode};
pub use necli_presentation::commands::menus::params::*;
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};
use serde_json::Value;
use std::sync::Arc;

pub(super) struct SettingsMenu {
    title: String,
    subtitle: String,
    items: Vec<super::super::definitions::contracts::MenuItem>,
    selected: usize,
    response: Option<tokio::sync::oneshot::Sender<Option<usize>>>,
    settings: Arc<dyn SettingsPort>,
    footer: String,
    active: Option<usize>,
    destructive: Option<usize>,
}
impl SettingsMenu {
    pub(super) fn new(
        request: ChoiceRequest,
        settings: Arc<dyn SettingsPort>,
        active: Option<usize>,
        destructive: Option<usize>,
    ) -> Self {
        let footer = ["menu.card_select", "menu.card_confirm", "menu.card_cancel"]
            .map(|key| localize(settings.as_ref(), key))
            .join("  ");
        Self {
            title: request.title,
            subtitle: request.subtitle,
            items: request.items,
            selected: request.selected,
            response: Some(request.response),
            settings,
            footer,
            active,
            destructive,
        }
    }
}
impl Overlay for SettingsMenu {
    fn hint(&self) -> &str {
        &self.footer
    }
    fn is_finished(&self) -> bool {
        self.response.is_none()
    }
    fn version(&self) -> Option<Value> {
        Some(self.selected.into())
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let settings = self.settings.as_ref();
        let dim = color_role(settings, "dim_text");
        let muted = color_role(settings, "muted");
        let desired = self
            .items
            .iter()
            .enumerate()
            .map(|(i, item)| {
                visible_width(&item.label)
                    + if self.active == Some(i) {
                        0
                    } else {
                        visible_width(&item.value)
                    }
                    + 5
            })
            .chain([visible_width(&self.title), visible_width(&self.subtitle)])
            .max()
            .unwrap_or_default()
            + 4;
        let width = usize::from(width).min(desired).max(4);
        let room = width.saturating_sub(4).max(1);
        let mut rows = Vec::new();
        for (text, style) in [
            (&self.title, color_role(settings, "accent").bold()),
            (&self.subtitle, muted),
        ] {
            if !text.is_empty() {
                rows.extend(
                    wrap_visible(text, room)
                        .into_iter()
                        .map(|t| Line::styled(t, style)),
                );
            }
        }
        rows.push(Line::default());
        for (i, item) in self.items.iter().enumerate() {
            let chosen = self.selected == i;
            let role = if self.destructive == Some(i) {
                rows.push(Line::styled("─".repeat(room), muted));
                color_role(settings, "error")
            } else {
                Default::default()
            };
            let (badge, tone) = if self.active == Some(i) {
                (
                    symbol(settings, "menu_icons.back", "◄"),
                    color_role(settings, "success"),
                )
            } else {
                (item.value.clone(), dim)
            };
            let badge_width = visible_width(&badge);
            if visible_width(&item.label) + badge_width + 5 > room {
                for line in wrap_visible(
                    &format!("{}  {badge}", item.label),
                    room.saturating_sub(3).max(1),
                ) {
                    rows.push(menu_row(vec![Span::raw(line)], room, chosen, 0, settings));
                }
            } else {
                rows.push(menu_row(
                    vec![
                        Span::styled(
                            cell(
                                &item.label,
                                room.saturating_sub(badge_width + 5).max(1),
                                "left",
                            ),
                            role,
                        ),
                        Span::styled(format!("  {badge}"), tone),
                    ],
                    room,
                    chosen,
                    0,
                    settings,
                ));
            }
        }
        let height = rows.len() + 2;
        let mut frame = catalog_frame("", "", rows, width, height, settings);
        frame[0] = Line::styled(format!("╭{}╮", "─".repeat(width - 2)), muted);
        Renderable::Styled(Text::from(frame))
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        let n = self.items.len();
        if n == 0 || self.is_finished() {
            return false;
        }
        let current = self.selected.min(n - 1);
        self.selected = match key {
            "up" | "k" => (current + n - 1) % n,
            "down" | "j" => (current + 1) % n,
            "home" => 0,
            "end" => n - 1,
            "pageup" | "page-up" => current.saturating_sub(5),
            "pagedown" | "page-down" => (current + 5).min(n - 1),
            other => {
                let choice = match other {
                    "escape" | "c-c" | "q" | "Q" => None,
                    "enter" => Some(current),
                    _ => {
                        let shortcut = if let Some(Event::Key(k)) = event {
                            match k.code {
                                KeyCode::Char(ch) => ch.to_digit(10).map(|d| d as usize),
                                _ => None,
                            }
                        } else {
                            other.parse::<usize>().ok()
                        };
                        let Some(index) =
                            shortcut.and_then(|v| v.checked_sub(1)).filter(|&i| i < n)
                        else {
                            return false;
                        };
                        Some(index)
                    }
                };
                if let Some(response) = self.response.take() {
                    let _ = response.send(choice);
                }
                return true;
            }
        };
        true
    }
}
