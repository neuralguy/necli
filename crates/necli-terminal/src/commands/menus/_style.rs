use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::{core::ports::settings::SettingsPort, interfaces::shared::localization::Localization};

pub(crate) async fn menu_error(
    ui: &dyn CommandUi,
    settings: &dyn SettingsPort,
    error: String,
) -> bool {
    ui.detailed_card(
        localize(settings, "common.error"),
        String::new(),
        vec![MenuItem::label(localize(settings, "common.ok"))],
        0,
        CardDetails {
            status: error,
            status_role: "error",
            ..Default::default()
        },
    )
    .await
    .is_some()
}

pub fn facts_line(parts: &[&str], settings: &dyn SettingsPort) -> String {
    let separator = settings.get("symbols.separator", " · ".into());
    parts
        .iter()
        .filter(|part| !part.is_empty())
        .copied()
        .collect::<Vec<_>>()
        .join(separator.as_str().unwrap_or(" · "))
}

/// Keep the menu spinner installed only for the lifetime of a blocking action.
/// Cancellation and errors also drop the guard and clear the dynamic zone.
pub(crate) struct MenuSpinner<'a>(&'a dyn CommandUi);
impl Drop for MenuSpinner<'_> {
    fn drop(&mut self) {
        self.0.dynamic_line("menu-wait", None);
    }
}
pub(crate) fn with_spinner(ui: &dyn CommandUi, label: String) -> MenuSpinner<'_> {
    ui.dynamic_line("menu-wait", Some(label));
    MenuSpinner(ui)
}
pub(crate) fn spinner_symbol(settings: &dyn SettingsPort, tick: usize) -> String {
    let source = settings.get("spinner.frames", serde_json::Value::Null);
    source
        .as_array()
        .filter(|frames| !frames.is_empty())
        .and_then(|frames| frames[tick % frames.len()].as_str())
        .unwrap_or("⠋")
        .to_owned()
}
pub(crate) fn spinner_frame(
    label: &str,
    settings: &dyn SettingsPort,
    tick: usize,
) -> Text<'static> {
    let frame = spinner_symbol(settings, tick);
    Text::styled(format!("  {frame} {label}"), color_role(settings, "info"))
}

// Legacy command adapters return approval as index 1. Keep that contract
// outside the terminal while displaying approval first and Cancel second.
pub async fn confirm_delete(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(
        question,
        ["common.cancel", "common.yes_delete"],
        1,
        settings,
        ui,
    )
    .await
}

pub(super) async fn confirm_reset(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(question, ["common.no", "common.yes"], 1, settings, ui).await
}

pub use self::danger_confirm_delete as confirm_server_delete;

pub async fn danger_confirm_delete(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(
        question,
        ["common.yes_delete", "common.cancel"],
        0,
        settings,
        ui,
    )
    .await
}

async fn danger_confirmation(
    question: String,
    keys: [&str; 2],
    approve: usize,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    let labels = keys.map(|key| MenuItem::label(localize(settings, key)));
    let footer = ChoiceOverlay::direct_select_footer(settings);
    ui.choose_local(
        question,
        String::new(),
        labels.into(),
        1 - approve,
        false,
        Box::new(move |request| Box::new(ChoiceOverlay::danger_select(request, footer))),
    )
    .await
        == Some(approve)
}

use crate::interfaces::cli::ui::{
    menu::{cell, clip_cell_text, row_avail},
    overlays::{
        color_role, localize, menu_item_divider, menu_row, scroll_window, search_surface, symbol,
        CardDetails, ChoiceOverlay,
    },
    text_layout::visible_width,
};
use ratatui::{
    style::Stylize,
    text::{Line, Span, Text},
};

/// Borderless CardMenu, as distinct from the framed settings and catalogs.
/// Keep metadata out of the label so search, clipping and width budgets use
/// consistent columns.
pub(super) async fn list_card(
    ui: &dyn CommandUi,
    title: String,
    items: Vec<MenuItem>,
    selected: usize,
    details: CardDetails,
    wrap_facts: bool,
) -> Option<usize> {
    ui.choose_local(
        title,
        details.facts.join("\n"),
        items,
        selected,
        false,
        Box::new(move |request| Box::new(ChoiceOverlay::list_card(request, details, wrap_facts))),
    )
    .await
}

pub(crate) struct CardList<'a> {
    pub title: &'a str,
    pub items: &'a [MenuItem],
    pub indices: &'a [usize],
    pub cursor: usize,
    pub query: &'a str,
    pub show_search: bool,
    pub details: &'a CardDetails,
    pub wrap_facts: bool,
    pub catalog: bool,
    pub columns: &'a [String],
}

fn wrap_fact(text: &str, width: usize) -> Vec<String> {
    let mut result = Vec::new();
    let mut row = String::new();
    let mut n = 0;
    for word in text.split_whitespace() {
        let length = word.chars().count();
        if n > 0 && n + 1 + length > width {
            result.push(std::mem::take(&mut row));
            n = 0;
        }
        if n > 0 {
            row.push(' ');
            n += 1;
        }
        row.push_str(word);
        n += length;
    }
    if !row.is_empty() {
        result.push(row);
    }
    result
}

pub(crate) fn more_note(n: usize, up: bool, settings: &dyn SettingsPort) -> Line<'static> {
    let indent = settings
        .get("spacing.menu_row_indent", 4.into())
        .as_u64()
        .unwrap_or(4)
        .min(256) as usize;
    more_note_with_indent(n, up, settings, indent)
}

pub(crate) fn more_note_with_indent(
    n: usize,
    up: bool,
    settings: &dyn SettingsPort,
    indent: usize,
) -> Line<'static> {
    let text = Localization::new(settings)
        .t(
            "shell.more_lines",
            serde_json::json!({"n":n}).as_object().unwrap(),
        )
        .unwrap_or_default();
    let arrow = if up {
        symbol(settings, "symbols.input_tokens", "↑")
    } else {
        symbol(settings, "symbols.output_tokens", "↓")
    };
    Line::styled(
        format!("{}{arrow} {text}", " ".repeat(indent)),
        color_role(settings, "dim_text"),
    )
}

impl CardList<'_> {
    pub(crate) fn render(
        &self,
        width: usize,
        budget: usize,
        settings: &dyn SettingsPort,
    ) -> Text<'static> {
        let dim = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent").bold();
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(width as u64) as usize;
        let search = self.show_search || !self.query.is_empty();
        let total = self.indices.len();
        let facts_width = width.saturating_sub(5).max(4);
        let facts = self
            .details
            .facts
            .iter()
            .map(|text| {
                if self.wrap_facts {
                    wrap_fact(text, facts_width)
                } else {
                    vec![clip_cell_text(text, facts_width, "…")]
                }
            })
            .collect::<Vec<_>>();
        let has_title = !self.catalog && !self.title.is_empty();
        let heading_rows = |facts: &[Vec<String>]| {
            let headings = usize::from(has_title) + facts.iter().map(Vec::len).sum::<usize>();
            headings
                + usize::from(headings > 0)
                + usize::from(search)
                + usize::from(self.catalog && search)
        };
        // Include overflowing header rows in the shortage, even when the
        // current filter has no matches. Clamping room first loses that debt.
        let budget = budget.max(4);
        let shortage = (heading_rows(&facts) + total.min(5)).saturating_sub(budget);
        let facts = &facts[..facts.len().saturating_sub(shortage)];
        let room = budget.saturating_sub(heading_rows(facts)).max(1);
        let (start, end, above, below) = scroll_window(total, self.cursor, room);
        let live = || {
            self.indices
                .iter()
                .copied()
                .filter(|&idx| !self.items[idx].is_separator())
        };
        let mut lines = Vec::new();
        if has_title {
            let status = clip_cell_text(&self.details.status, 28, "…");
            let reserve = if status.is_empty() { 16 } else { 34 };
            let mut title = Line::from(vec![
                Span::raw(" ".repeat(indent)),
                Span::styled(
                    clip_cell_text(self.title, width.saturating_sub(reserve).max(8), "…"),
                    accent,
                ),
            ]);
            let count = live().count();
            let counter = if count >= 8 || above + below > 0 {
                let position = self
                    .indices
                    .iter()
                    .take(self.cursor + 1)
                    .filter(|&&i| !self.items[i].is_separator())
                    .count();
                format!("{position}/{count}")
            } else {
                String::new()
            };
            let right = visible_width(&status)
                + counter.len()
                + 2 * usize::from(!status.is_empty() && !counter.is_empty());
            if right > 0 {
                title.push_span(Span::raw(
                    " ".repeat(width.saturating_sub(title.width() + right + 1).max(2)),
                ));
                if !status.is_empty() {
                    let role = if self.details.status_role.is_empty() {
                        "muted"
                    } else {
                        self.details.status_role
                    };
                    title.push_span(Span::styled(status, color_role(settings, role)));
                    if !counter.is_empty() {
                        title.push_span(Span::raw("  "));
                    }
                }
                if !counter.is_empty() {
                    title.push_span(Span::styled(counter, dim));
                }
            }
            lines.push(title);
        }
        for fact in facts.iter().flatten() {
            lines.push(Line::styled(format!("  {fact}"), dim));
        }
        if !lines.is_empty() {
            lines.push(Line::default());
        }
        if search {
            lines.push(search_surface(
                self.query,
                self.query.chars().count(),
                &localize(settings, "menu.card_search"),
                width,
                settings,
            ));
            if self.catalog {
                lines.push(Line::default());
            }
        }
        if self.indices.is_empty() {
            lines.push(Line::styled(
                format!("  {}", localize(settings, "common.no_data")),
                dim,
            ));
            return Text::from(lines);
        }
        let label = live()
            .map(|idx| visible_width(&self.items[idx].label))
            .max()
            .unwrap_or_default();
        let badge = live()
            .map(|idx| visible_width(&self.items[idx].value))
            .max()
            .unwrap_or_default();
        let icons = live()
            .filter_map(|idx| self.details.decorations.get(idx))
            .map(|d| visible_width(&d.icon))
            .max()
            .unwrap_or_default();
        let free = row_avail(width, &"x".repeat(icons), settings);
        let column = live()
            .filter_map(|i| self.columns.get(i))
            .map(|value| visible_width(value))
            .max()
            .unwrap_or_default();
        let fixed =
            (if badge > 0 { badge + 2 } else { 0 }) + if column > 0 { column + 2 } else { 0 };
        let spare = free.saturating_sub(fixed + label.min((free / 2).max(24)) + 2);
        let hint = if spare >= 8 { spare + 2 } else { 0 };
        let label = label.max(1).min(free.saturating_sub(fixed + hint).max(8));
        if above > 0 {
            lines.push(more_note(above, true, settings));
        }
        for pos in start..end {
            let idx = self.indices[pos];
            let item = &self.items[idx];
            if item.is_separator() {
                lines.push(menu_item_divider(
                    item,
                    pos,
                    self.indices.len(),
                    width,
                    settings,
                ));
                continue;
            }
            let decor = self
                .details
                .decorations
                .get(idx)
                .cloned()
                .unwrap_or_default();
            let mut cells = Vec::new();
            if !decor.icon.is_empty() {
                cells.push(Span::styled(
                    format!("{} ", decor.icon),
                    color_role(settings, decor.icon_role),
                ));
            } else if icons != 0 && decor.label_role != "action" {
                cells.push(Span::raw("  "));
            }
            let role = if decor.label_role == "action" {
                accent
            } else {
                color_role(settings, decor.label_role)
            };
            cells.push(Span::styled(cell(&item.label, label, "left"), role));
            if hint > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&item.hint, hint - 2, "left")),
                    dim,
                ));
            }
            if column > 0 {
                let value = self
                    .columns
                    .get(idx)
                    .map(String::as_str)
                    .unwrap_or_default();
                cells.push(Span::styled(
                    format!("  {}", cell(value, column, "right")),
                    dim,
                ));
            }
            if badge > 0 {
                let style = if decor.badge_role.is_empty() {
                    dim
                } else {
                    color_role(settings, decor.badge_role)
                };
                cells.push(Span::styled(
                    format!("  {}", cell(&item.value, badge, "right")),
                    style,
                ));
            }
            lines.push(menu_row(cells, width, self.cursor == pos, indent, settings));
        }
        if below > 0 {
            lines.push(more_note(below, false, settings));
        }
        Text::from(lines)
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn fact_wrap_preserves_words_and_hyphens() {
        assert_eq!(
            super::wrap_fact("Один два три-четыре", 8),
            ["Один два", "три-четыре"]
        );
        assert_eq!(super::wrap_fact("one two three", 7), ["one two", "three"]);
    }
}

#[cfg(test)]
mod spinner_tests {
    use super::*;
    use crate::core::models::primitives::JsonMap;
    use ratatui::style::{Color, Modifier};
    use serde_json::{json, Value};

    struct SpinnerSettings;
    impl SettingsPort for SpinnerSettings {
        fn get(&self, key: &str, fallback: Value) -> Value {
            match key {
                "spinner.frames" => json!(["◴", "◷", "◶"]),
                "colors.info" => json!("#71c6fa"),
                _ => fallback,
            }
        }
        fn set_value(&self, _: &str, _: Value) -> Result<(), String> {
            unreachable!()
        }
        fn set_values(&self, _: JsonMap) -> Result<(), String> {
            unreachable!()
        }
    }

    #[test]
    fn menu_wait_and_busy_keep_their_distinct_indents_and_styles() {
        let menu = spinner_frame("Загрузка", &SpinnerSettings, 4);
        assert_eq!(menu.lines[0].to_string(), "  ◷ Загрузка");
        assert_eq!(menu.style.fg, Some(Color::Rgb(0x71, 0xc6, 0xfa)));
        let busy = crate::interfaces::cli::commands::activity_display::busy_frame(
            "Сжатие",
            &SpinnerSettings,
            std::time::Duration::from_millis(160),
        );
        assert_eq!(busy.lines[0].to_string(), "◶ Сжатие");
        assert!(busy.lines[0].spans[0]
            .style
            .add_modifier
            .contains(Modifier::BOLD));
        assert!(busy.lines[0].spans[1].style.add_modifier.is_empty());
    }
}
