use crate::{
    core::ports::settings::SettingsPort,
    interfaces::{
        cli::ui::{
            agent::{theme_preview::render_theme_preview, tool_view::ansi_rows_for_panel},
            overlay::{Overlay, OverlayProperties},
            rendering::Renderable,
            text_layout::clip_visible,
        },
        shared::localization::Localization,
    },
};
use crossterm::event::Event;
pub use necli_presentation::commands::menus::themes::themes_interactive;
use necli_presentation::commands::menus::themes::{ThemeRow, ThemeSelector as ThemeCatalog};
use ratatui::{
    style::Stylize,
    text::{Line, Text},
};
use serde_json::Value;
use std::cell::Cell;
use tokio::sync::oneshot;

pub struct ThemeSelector {
    catalog: ThemeCatalog,
    query: String,
    clear_query: bool,
    height: Cell<usize>,
    response: Option<oneshot::Sender<Option<(String, String)>>>,
    finished: bool,
}
impl std::ops::Deref for ThemeSelector {
    type Target = ThemeCatalog;
    fn deref(&self) -> &ThemeCatalog {
        &self.catalog
    }
}
impl std::ops::DerefMut for ThemeSelector {
    fn deref_mut(&mut self) -> &mut ThemeCatalog {
        &mut self.catalog
    }
}
impl From<ThemeCatalog> for ThemeSelector {
    fn from(catalog: ThemeCatalog) -> Self {
        Self {
            catalog,
            query: String::new(),
            clear_query: false,
            height: Cell::new(22),
            response: None,
            finished: false,
        }
    }
}
impl ThemeSelector {
    pub fn new(settings: &dyn SettingsPort) -> Result<Self, String> {
        ThemeCatalog::new(settings).map(Self::from)
    }
    pub fn attach(&mut self) -> oneshot::Receiver<Option<(String, String)>> {
        let (tx, rx) = oneshot::channel();
        self.response = Some(tx);
        rx
    }
    fn finish(&mut self, value: Option<(String, String)>) {
        self.finished = true;
        if let Some(response) = self.response.take() {
            let _ = response.send(value);
        }
    }
    fn preview_row(&self) -> Option<&ThemeRow> {
        self.order.get(self.selected).map(|&row| &self.rows[row])
    }
    fn cursor(&mut self, delta: isize) {
        if !self.order.is_empty() {
            self.selected =
                (self.selected as isize + delta).rem_euclid(self.order.len() as isize) as usize;
        }
    }
}
impl Overlay for ThemeSelector {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: true,
            restore_input_to_bottom: false,
            hint_margin_rows: 1,
            ..Default::default()
        }
    }
    fn hint(&self) -> &str {
        &self.hint
    }
    fn background_color(&self) -> Option<&str> {
        self.preview_row()?
            .document()?
            .get("colors")?
            .get("bg_output")?
            .as_str()
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.height.set(rows);
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn on_text_changed(&mut self, text: &str) {
        if self.query == text {
            return;
        }
        self.query = text.to_owned();
        let needle = text.trim().to_lowercase();
        self.order = self
            .rows
            .iter()
            .enumerate()
            .filter(|(_, row)| {
                needle
                    .split_whitespace()
                    .all(|word| row.name.to_lowercase().contains(word))
            })
            .map(|(i, _)| i)
            .collect();
        self.selected = 0;
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.clear_query)
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        match key {
            "escape" if !self.query.is_empty() => {
                self.on_text_changed("");
                self.clear_query = true;
            }
            "escape" | "c-c" => self.finish(None),
            "enter" => {
                let item = self.choice_at(self.selected);
                if item.is_some() {
                    self.finish(item);
                }
            }
            "space" | " " => {
                if let Some(&index) = self.order.get(self.selected) {
                    let row = &mut self.rows[index];
                    if row.variants.len() > 1 {
                        row.current = (row.current + 1) % row.variants.len();
                    }
                }
            }
            "up" => self.cursor(-1),
            "down" => self.cursor(1),
            "pageup" | "page-up" => self.selected = self.selected.saturating_sub(5),
            "pagedown" | "page-down" => {
                self.selected = self
                    .selected
                    .saturating_add(5)
                    .min(self.order.len().saturating_sub(1))
            }
            _ => return false,
        }
        true
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        use crate::interfaces::cli::ui::{
            configuration::legacy_read::current_ui_settings,
            menu::{cell, row_avail},
            overlays::{color_role, menu_row, scroll_window, search_surface, symbol},
            text_layout::visible_width,
        };
        use ratatui::text::Span;
        let owner = current_ui_settings();
        let settings = owner.as_ref();
        let width = usize::from(width);
        let budget = self.height.get().max(1);
        let list = (width / 4).clamp(18, 30);
        let preview_width = width.saturating_sub(list + 3);
        let split = preview_width >= 54 && !self.order.is_empty();
        let list = if split { list } else { width };
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(list as u64) as usize;
        let gap = settings
            .get("spacing.menu_column_gap", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(list as u64) as usize;
        let accent = color_role(settings, "accent");
        let dim = color_role(settings, "dim_text");
        let show_search = self.rows.len() >= 10 || !self.query.is_empty();
        let rows_room = budget
            .max(4)
            .saturating_sub(2 + usize::from(show_search))
            .max(1);
        let (start, end, above, below) = scroll_window(self.order.len(), self.selected, rows_room);
        let mut title = Line::from(vec![
            Span::raw(" ".repeat(indent)),
            Span::styled(
                clip_visible(&self.title, list.saturating_sub(16).max(8), "…"),
                accent.bold(),
            ),
        ]);
        if self.order.len() >= 8 || above + below > 0 {
            let count = format!("{}/{}", self.selected + 1, self.order.len());
            title.push_span(Span::raw(
                " ".repeat(list.saturating_sub(title.width() + count.len() + 1).max(2)),
            ));
            title.push_span(Span::styled(count, dim));
        }
        let mut lines = vec![title, Line::default()];
        if show_search {
            lines.push(search_surface(
                &self.query,
                self.query.chars().count(),
                &self.search,
                list,
                settings,
            ));
        }
        let more = |n: usize, up: bool| {
            let args = serde_json::json!({"n":n});
            let text = Localization::new(settings)
                .t("shell.more_lines", args.as_object().unwrap())
                .unwrap_or_default();
            let arrow = if up {
                symbol(settings, "symbols.input_tokens", "↑")
            } else {
                symbol(settings, "symbols.output_tokens", "↓")
            };
            Line::styled(format!("{}{arrow} {text}", " ".repeat(indent)), dim)
        };
        if above > 0 {
            lines.push(more(above, true));
        }
        let icon = |row: &ThemeRow| {
            self.icons
                .get(row.variant())
                .map(String::as_str)
                .unwrap_or_default()
        };
        let icons = self
            .order
            .iter()
            .map(|&i| visible_width(icon(&self.rows[i])))
            .max()
            .unwrap_or(0);
        let max_label = self
            .order
            .iter()
            .map(|&i| visible_width(&self.rows[i].name))
            .max()
            .unwrap_or(1);
        let free = row_avail(list, &"x".repeat(icons), settings);
        let fixed = 3 * usize::from((0..self.order.len()).any(|i| self.active_at(i)));
        let spare = free.saturating_sub(fixed + max_label.min((free / 2).max(24)) + 2);
        let hint_space = if spare >= 8 { spare + 2 } else { 0 };
        let label_width = max_label.min(free.saturating_sub(fixed + hint_space).max(8));
        for local in start..end {
            let row = &self.rows[self.order[local]];
            let mut cells = vec![
                Span::styled(format!("{} ", icon(row)), accent),
                Span::raw(cell(&row.name, label_width, "left")),
            ];
            if hint_space > 0 {
                cells.push(Span::styled(" ".repeat(hint_space), dim));
            }
            if self.active_at(local)
                && indent + 2 + icons + 1 + label_width + hint_space + gap + 1 < list
            {
                cells.push(Span::styled(
                    format!(
                        "{}{}",
                        " ".repeat(gap),
                        symbol(settings, "menu_icons.back", "◄")
                    ),
                    color_role(settings, "success"),
                ));
            }
            lines.push(menu_row(
                cells,
                list,
                self.selected == local,
                indent,
                settings,
            ));
        }
        if below > 0 {
            lines.push(more(below, false));
        }
        if self.order.is_empty() {
            lines.push(Line::styled(format!("  {}", self.no_data), dim));
        }
        if split {
            if let Some(doc) = self.preview_row().and_then(ThemeRow::document) {
                if let Some(colors) = doc.get("colors").and_then(Value::as_object) {
                    let preview = render_theme_preview(colors, preview_width, Some(doc), true);
                    let preview = ansi_rows_for_panel(&preview);
                    let count = lines.len().max(preview.len()).min(budget);
                    lines.resize_with(count, Line::default);
                    for (n, line) in lines.iter_mut().enumerate() {
                        // Only the left cell inherits selection and marker
                        // styles. The preview has its own independent palette.
                        for span in &mut line.spans {
                            span.style = line.style.patch(span.style);
                        }
                        line.style = Default::default();
                        let room = list.saturating_sub(visible_width(&line.to_string()));
                        line.push_span(Span::raw(" ".repeat(room + 3)));
                        if let Some(right) = preview.get(n) {
                            line.spans.extend(right.spans.iter().cloned());
                        }
                    }
                }
            }
        }
        Renderable::Styled(Text::from(lines))
    }
}
