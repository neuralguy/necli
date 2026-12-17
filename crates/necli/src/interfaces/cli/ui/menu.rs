//! Terminal selectors shared by synchronous startup and the live interactive UI.
use super::{
    overlay::{Overlay, OverlayProperties},
    rendering::Renderable,
    text_layout::{clip_visible, visible_width},
};
use crate::{
    core::{models::providers::ModelConfigurationView, ports::settings::SettingsPort},
    interfaces::{
        cli::commands::definitions::contracts::{CommandUi, MenuItem},
        shared::localization::Localization,
    },
};
use crossterm::event::{Event, KeyCode, KeyModifiers};
use ratatui::{
    style::{Style, Stylize},
    text::{Line, Text},
};
use serde_json::{json, Value};
use std::{cell::Cell, collections::BTreeSet, sync::Arc};
use tokio::sync::oneshot;

pub fn _format_context_limit(limit: i64) -> String {
    if limit >= 1_000_000 {
        format!("{}M", limit / 1_000_000)
    } else if limit >= 1_000 {
        format!("{}K", limit / 1_000)
    } else {
        limit.to_string()
    }
}
/// Fill the part of a double-width glyph that fits before the ellipsis.
/// Keep that padding here, not in generic text clipping.
pub(crate) fn clip_cell_text(value: &str, width: usize, tail: &str) -> String {
    let mut clipped = clip_visible(value, width, tail);
    if !clipped.is_empty() && clipped != value {
        let gap = width.saturating_sub(visible_width(&clipped));
        if gap > 0 {
            clipped.insert_str(clipped.len() - tail.len(), &" ".repeat(gap));
        }
    }
    clipped
}

pub fn cell(value: &str, width: usize, align: &str) -> String {
    let text = clip_cell_text(value, width, "…");
    let n = width.saturating_sub(visible_width(&text));
    let left = match align {
        "right" => n,
        "center" => n / 2,
        _ => 0,
    };
    format!("{}{text}{}", " ".repeat(left), " ".repeat(n - left))
}
pub fn row_avail(width: usize, mark: &str, settings: &dyn SettingsPort) -> usize {
    let indent = settings
        .get("spacing.menu_row_indent", 2.into())
        .as_u64()
        .unwrap_or(2) as usize;
    width
        .saturating_sub(
            indent
                + 1
                + if mark.is_empty() {
                    0
                } else {
                    visible_width(mark) + 1
                },
        )
        .max(4)
}
pub fn columns(cells: &[(&str, &str)]) -> String {
    cells
        .iter()
        .map(|&(text, style)| {
            if style.is_empty() {
                text.to_owned()
            } else {
                format!("{style}{text}\x1b[0m")
            }
        })
        .collect()
}
pub fn _normalize_panel_key(key: &str) -> &str {
    match key {
        "c-p" => "ctrl-p",
        "space" => " ",
        _ => key,
    }
}
fn t(settings: &dyn SettingsPort, key: &str) -> String {
    Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
pub type ModelGroup = Arc<dyn Fn(&str) -> String + Send + Sync>;
pub type ModelGroupOrder = Arc<dyn Fn(&str) -> i64 + Send + Sync>;
#[derive(Default, Clone)]
pub struct ModelMenuOptions {
    pub current_id: String,
    pub current_provider_id: String,
    pub provider_name: String,
    pub title: String,
    pub group_labels: Option<Vec<String>>,
    /// Usage can change while the provider catalog is open.
    pub live_group_labels: Option<Arc<parking_lot::RwLock<Vec<String>>>>,
    pub model_group: Option<ModelGroup>,
    pub model_group_order: Option<ModelGroupOrder>,
    pub action_indices: Vec<usize>,
    pub catalog: bool,
}
#[derive(Clone, Copy)]
struct CachedModelLayout {
    room: usize,
    revision: usize,
    name: usize,
    fields: [usize; 4],
}

pub struct ModelSelector {
    pub settings: Arc<dyn SettingsPort>,
    pub models: Vec<ModelConfigurationView>,
    pub options: ModelMenuOptions,
    pub groups: Vec<String>,
    pub order: Vec<usize>,
    pub query: String,
    pub selected: usize,
    pub pinned_count: usize,
    pub pinned_models: BTreeSet<(String, String)>,
    base_order: Vec<usize>,
    flat_rows: Vec<(Option<usize>, String)>,
    row_of_pos: Vec<usize>,
    fields: Vec<[String; 4]>,
    catalog_columns: [usize; 3],
    catalog_name_width: usize,
    catalog_group_width: usize,
    haystacks: Vec<String>,
    response: Option<oneshot::Sender<Option<usize>>>,
    reset_text: bool,
    finished: bool,
    rows: Cell<usize>,
    field_cursor: Cell<usize>,
    footer: String,
    revision: usize,
    layout: Cell<Option<CachedModelLayout>>,
    error: Option<String>,
}
impl ModelSelector {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        models: Vec<ModelConfigurationView>,
        options: ModelMenuOptions,
    ) -> Result<Self, String> {
        use unicode_casefold::UnicodeCaseFold;
        let mut base_order = (0..models.len()).collect::<Vec<_>>();
        let groups = if let Some(labels) = &options.group_labels {
            if labels.len() != models.len() {
                return Err("group_labels must match the model count".into());
            }
            labels.clone()
        } else if models.is_empty() {
            vec![]
        } else {
            let (Some(group), Some(order)) = (&options.model_group, &options.model_group_order)
            else {
                return Err("model grouping callbacks are required without group_labels".into());
            };
            let labels = models
                .iter()
                .map(|m| {
                    group(if m.display_name.is_empty() {
                        &m.model_id
                    } else {
                        &m.display_name
                    })
                })
                .collect::<Vec<_>>();
            base_order.sort_by_key(|&i| (order(&labels[i]), models[i].display_name.clone()));
            labels
        };
        let haystacks = models
            .iter()
            .enumerate()
            .map(|(i, m)| {
                format!(
                    "{} {} {}",
                    m.display_name,
                    m.model_id,
                    if options.group_labels.is_some() {
                        &groups[i]
                    } else {
                        ""
                    }
                )
                .case_fold()
                .collect::<String>()
            })
            .collect();
        let pinned_models = if options.catalog {
            settings
                .get("pinned_models", json!([]))
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|e| Some((e[0].as_str()?.into(), e[1].as_str()?.into())))
                .collect()
        } else {
            BTreeSet::new()
        };
        let mut keys = vec![
            ("type", "menu.action_search"),
            ("↑↓", "menu.action_move"),
            ("pgup/pgdn", "menu.action_page"),
            ("enter", "menu.action_select"),
        ];
        if options.catalog {
            keys.push(("ctrl+p", "menu.action_pin"));
        }
        keys.push(("esc", "menu.action_close"));
        let footer = super::overlays::menu_hints(settings.as_ref(), &keys);
        // Provider model data is fixed for the life of a selector.
        // Price and context strings should not be allocated on every redraw.
        let fields: Vec<_> = models
            .iter()
            .map(|m| Self::metadata(m, options.catalog))
            .collect();
        let mut catalog_columns = ["Input", "Output", "Context"].map(visible_width);
        if options.catalog {
            for (index, row) in fields.iter().enumerate() {
                if !options.action_indices.contains(&index) {
                    for (size, value) in catalog_columns.iter_mut().zip(row) {
                        *size = (*size).max(visible_width(value));
                    }
                }
            }
        }
        let mut panel = Self {
            settings,
            models,
            options,
            groups,
            order: vec![],
            query: String::new(),
            selected: 0,
            pinned_count: 0,
            pinned_models,
            base_order,
            flat_rows: Vec::new(),
            row_of_pos: Vec::new(),
            fields,
            catalog_columns,
            catalog_name_width: 0,
            catalog_group_width: 0,
            haystacks,
            response: None,
            reset_text: false,
            finished: false,
            rows: Cell::new(16),
            field_cursor: Cell::new(0),
            footer,
            revision: 0,
            layout: Cell::new(None),
            error: None,
        };
        panel.rebuild();
        panel.selected = panel
            .order
            .iter()
            .position(|&index| panel.active(index))
            .unwrap_or_default();
        Ok(panel)
    }
    pub fn attach(&mut self) -> oneshot::Receiver<Option<usize>> {
        let (tx, rx) = oneshot::channel();
        self.response = Some(tx);
        rx
    }
    fn active(&self, index: usize) -> bool {
        let model = &self.models[index];
        model.model_id == self.options.current_id
            && (!self.options.catalog || model.provider_id == self.options.current_provider_id)
    }
    fn identity(&self, index: usize) -> (String, String) {
        let model = &self.models[index];
        (model.provider_id.clone(), model.model_id.clone())
    }
    fn action(&self, index: usize) -> bool {
        self.options.action_indices.contains(&index)
    }
    fn rebuild(&mut self) {
        use unicode_casefold::UnicodeCaseFold;
        let search = self.query.case_fold().collect::<String>();
        let tokens: Vec<_> = search.split_whitespace().collect();
        let mut order = self
            .base_order
            .iter()
            .copied()
            .filter(|&i| {
                tokens
                    .iter()
                    .all(|&token| self.haystacks[i].contains(token))
            })
            .collect::<Vec<_>>();
        if self.options.catalog {
            let mut providers = Vec::new();
            for &i in &order {
                let id = &self.models[i].provider_id;
                if !providers.contains(&id) {
                    providers.push(id)
                }
            }
            order.sort_by_key(|&i| {
                (
                    self.action(i),
                    providers
                        .iter()
                        .position(|&p| p == &self.models[i].provider_id),
                )
            });
            let mut pinned = order
                .iter()
                .copied()
                .filter(|&i| !self.action(i) && self.pinned_models.contains(&self.identity(i)))
                .collect::<Vec<_>>();
            self.pinned_count = pinned.len();
            pinned.append(&mut order);
            order = pinned;
        }
        self.order = order;
        self.rebuild_rows();
        self.selected = self.selected.min(self.order.len().saturating_sub(1));
        self.revision += 1;
    }
    pub fn original(&self, position: usize) -> Option<usize> {
        self.order.get(position).copied()
    }
    pub fn items(&self) -> Vec<MenuItem> {
        self.order
            .iter()
            .enumerate()
            .map(|(pos, &index)| {
                let model = &self.models[index];
                MenuItem {
                    label: self.label(pos, index),
                    hint: self.groups[index].clone(),
                    value: model.model_id.clone(),
                }
            })
            .collect()
    }
    fn label(&self, pos: usize, index: usize) -> String {
        let m = &self.models[index];
        let mut text = if m.display_name.is_empty() {
            m.model_id.clone()
        } else {
            m.display_name.clone()
        };
        if pos < self.pinned_count {
            text.push_str(&format!(" ({})", m.provider_id))
        }
        text
    }
    fn toggle_pin(&mut self) -> bool {
        let Some(index) = self
            .original(self.selected)
            .filter(|&i| self.options.catalog && !self.action(i))
        else {
            return false;
        };
        let id = self.identity(index);
        let previous = self.pinned_models.clone();
        let keep = if self.pinned_models.remove(&id) {
            Some(if self.selected >= self.pinned_count {
                self.selected.saturating_sub(1)
            } else {
                self.selected
            })
        } else {
            self.pinned_models.insert(id);
            None
        };
        if let Err(error) = self
            .settings
            .set_value("pinned_models", json!(self.pinned_models))
        {
            self.pinned_models = previous;
            self.error = Some(error);
            return true;
        }
        self.error = None;
        self.rebuild();
        self.selected = keep
            .or_else(|| self.order.iter().position(|&i| i == index))
            .unwrap_or_default()
            .min(self.order.len().saturating_sub(1));
        true
    }
    fn finish(&mut self, index: Option<usize>) {
        if let Some(tx) = self.response.take() {
            let _ = tx.send(index);
        }
        self.finished = true
    }
}
impl ModelSelector {
    pub fn title(&self) -> String {
        if !self.options.title.is_empty() {
            return self.options.title.clone();
        }
        if !self.options.provider_name.is_empty() {
            let args = json!({"name":self.options.provider_name});
            if let Ok(title) =
                Localization::new(&*self.settings).t("menu.models_for", args.as_object().unwrap())
            {
                return title;
            }
        }
        t(&*self.settings, "menu.model_title")
    }
    /// Maintain flat rows and a cursor index without cloning every model name,
    /// rebuilding groups, or scanning all rows once per arrow key.
    fn rebuild_rows(&mut self) {
        self.flat_rows.clear();
        self.row_of_pos.clear();
        self.catalog_name_width = 0;
        if self.options.catalog {
            self.catalog_group_width = self
                .groups
                .iter()
                .map(|name| visible_width(name) + 2)
                .max()
                .unwrap_or_default();
        }
        let mut last = None;
        let mut actions_started = false;
        for (pos, &index) in self.order.iter().enumerate() {
            if self.options.catalog && self.action(index) {
                if !actions_started {
                    self.flat_rows.push((None, String::new()));
                    actions_started = true
                }
            } else {
                let pin = pos < self.pinned_count;
                let key = if pin {
                    ""
                } else if self.options.catalog {
                    &self.models[index].provider_id
                } else {
                    &self.groups[index]
                };
                if last != Some((pin, key)) {
                    self.flat_rows.push((
                        None,
                        if pin {
                            "Pinned".into()
                        } else {
                            self.groups[index].clone()
                        },
                    ));
                    last = Some((pin, key))
                }
            }
            self.row_of_pos.push(self.flat_rows.len());
            let label = if self.options.catalog {
                let label = self.label(pos, index);
                self.catalog_name_width = self.catalog_name_width.max(visible_width(&label));
                label
            } else {
                // Inline lists draw their existing display_name directly.
                String::new()
            };
            self.flat_rows.push((Some(pos), label));
        }
    }
    fn metadata(model: &ModelConfigurationView, catalog: bool) -> [String; 4] {
        let price = |value: f64| {
            if catalog {
                format!("{value:.2}$")
            } else {
                format!("${value:.2}")
            }
        };
        [
            price(model.input_price),
            price(model.output_price),
            _format_context_limit(model.context_window),
            model.model_id.clone(),
        ]
    }
    fn render_catalog(&self, width: usize) -> Vec<Line<'static>> {
        use super::overlays::{
            catalog_frame, color_role, menu_group_divider, menu_row, search_surface,
        };
        use ratatui::text::Span;
        let settings = self.settings.as_ref();
        let count = self.order.len();
        let width = width.max(12);
        let height = self.rows.get().saturating_sub(3).max(5);
        let body = height.saturating_sub(5).max(1);
        let entries = &self.flat_rows;
        let active = self
            .row_of_pos
            .get(self.selected)
            .copied()
            .unwrap_or_default();
        let first = active
            .saturating_sub(body / 2)
            .min(entries.len().saturating_sub(body));
        let headings = ["Input", "Output", "Context"];
        let widths = self.catalog_columns;
        let format = |values: &[&str]| {
            values
                .iter()
                .zip(widths)
                .map(|(value, size)| cell(value, size, "left"))
                .collect::<Vec<_>>()
                .join("   ")
        };
        let metadata = widths.iter().sum::<usize>() + 6;
        let show_columns = width.saturating_sub(4 + metadata + 2) >= 24;
        let name = self.catalog_name_width;
        let groups = self.catalog_group_width;
        let width = width.min((name + 2 + 5 + metadata + 8).max(groups) + 4);
        let inner = width - 4;
        let muted = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent");
        let mut lines = vec![
            search_surface(
                &self.query,
                self.field_cursor.get(),
                &t(settings, "menu.models_search_placeholder"),
                inner,
                settings,
            ),
            Line::default(),
            if show_columns {
                Line::styled(
                    format!(
                        "{}{}",
                        " ".repeat(inner.saturating_sub(metadata + 6)),
                        format(&headings)
                    ),
                    muted,
                )
            } else {
                Line::default()
            },
        ];
        if count == 0 {
            lines.push(Line::styled(
                t(settings, "common.no_data"),
                color_role(settings, "muted"),
            ));
        }
        for (row, (pos, label)) in entries.iter().cloned().enumerate().skip(first).take(body) {
            let Some(pos) = pos else {
                lines.push(if label.is_empty() {
                    // With no visible models there is no group before the actions.
                    if row == 0 {
                        Line::default()
                    } else {
                        menu_group_divider(inner, settings)
                    }
                } else {
                    Line::styled(format!("  {label}"), accent.bold())
                });
                continue;
            };
            let index = self.order[pos];
            let action = self.action(index);
            let active = if !action && self.active(index) {
                "✓"
            } else {
                " "
            };
            let right = if show_columns && !action {
                let col = &self.fields[index];
                format!("{}  {active}  ", format(&[&col[0], &col[1], &col[2]]))
            } else {
                format!("{active}  ")
            };
            let gap = if show_columns { 5 } else { 2 };
            let label = if action { label } else { format!("  {label}") };
            let width = inner.saturating_sub(visible_width(&right) + gap + 3).max(1);
            let spans = vec![
                Span::raw(cell(&label, width, "left")),
                Span::styled(format!("{}{right}", " ".repeat(gap)), muted),
            ];
            lines.push(menu_row(spans, inner, pos == self.selected, 0, settings));
        }
        if let Some(error) = self.error.as_ref() {
            lines.push(Line::styled(error.clone(), color_role(settings, "error")));
        }
        let pos = format!(" {}/{} ", (self.selected + 1).min(count), count);
        catalog_frame(&self.title(), &pos, lines, width, height, settings)
    }
    /// Size each column to its longest visible value. Drop trailing fields
    /// before truncating model names. Retain the calculation across cursor
    /// movement, but not a resize or new filter.
    fn list_layout(&self, room: usize, model: &str, headers: &[String; 4]) -> (usize, [usize; 4]) {
        if let Some(layout) = self.layout.get() {
            if layout.room == room && layout.revision == self.revision {
                return (layout.name, layout.fields);
            }
        }
        let mut name = visible_width(model) + 2;
        let mut fields = headers.each_ref().map(|s| visible_width(s));
        for &index in &self.order {
            name = name.max(visible_width(&self.models[index].display_name) + 2);
            for (size, value) in fields.iter_mut().zip(&self.fields[index]) {
                *size = (*size).max(visible_width(value));
            }
        }
        fields[3] = fields[3].min(34);
        for keep in (0..=4).rev() {
            fields[keep..].fill(0);
            let used = fields
                .iter()
                .filter(|&&w| w > 0)
                .map(|w| w + 2)
                .sum::<usize>();
            let remaining = room.saturating_sub(used);
            if remaining >= 16 || keep == 0 {
                name = name.min(remaining).max(10);
                break;
            }
        }
        self.layout.set(Some(CachedModelLayout {
            room,
            revision: self.revision,
            name,
            fields,
        }));
        (name, fields)
    }

    pub fn render_lines(&self, width: usize) -> Vec<Line<'static>> {
        if self.options.catalog {
            return self.render_catalog(width);
        }
        use super::overlays::{color_role, menu_row, scroll_window, search_surface, symbol};
        use crate::interfaces::cli::commands::menus::_style::more_note;
        use ratatui::text::Span;

        let settings = self.settings.as_ref();
        let spacing = |key: &str, default: u64| {
            settings
                .get(key, default.into())
                .as_u64()
                .unwrap_or(default)
                .min(width as u64) as usize
        };
        let indent = spacing("spacing.menu_indent", 2);
        let room = width.saturating_sub(spacing("spacing.menu_row_indent", 4) + 1);
        let accent = color_role(settings, "accent");
        let dim = color_role(settings, "dim_text");
        let muted = color_role(settings, "muted");
        let success = color_role(settings, "success");
        let total = self.order.len();
        let position = format!("{}/{}", self.selected + 1, total);
        let show_position = total > 0 && visible_width(&position) + 8 <= room;
        let reserve = if show_position {
            visible_width(&position) + 2
        } else {
            0
        };
        let title = clip_visible(&self.title(), room.saturating_sub(reserve).max(4), "…");
        let mut heading = vec![
            Span::raw(" ".repeat(indent)),
            Span::styled(title.clone(), accent.bold()),
        ];
        if show_position {
            let gap =
                width.saturating_sub(indent + visible_width(&title) + visible_width(&position) + 1);
            heading.push(Span::raw(" ".repeat(gap.max(2))));
            heading.push(Span::styled(position, dim));
        }
        let mut lines = vec![
            Line::from(heading),
            search_surface(
                &self.query,
                self.query.chars().count(),
                &t(settings, "menu.models_search_placeholder"),
                width,
                settings,
            ),
        ];
        if self.order.is_empty() {
            lines.push(Line::styled(
                format!("  {}", t(settings, "common.no_data")),
                dim,
            ));
            return lines;
        }

        let model = t(settings, "menu.col_model");
        let headers = [
            "menu.col_input",
            "menu.col_output",
            "menu.col_context",
            "menu.col_id",
        ]
        .map(|key| t(settings, key));
        let (name_width, widths) = self.list_layout(room, &model, &headers);
        let append = |cells: &mut Vec<Span<'static>>, fields: &[String; 4], header: bool| {
            for (i, (&size, value)) in widths.iter().zip(fields).enumerate() {
                if size > 0 {
                    let field = cell(value, size, if i == 3 { "left" } else { "right" });
                    cells.push(Span::styled(
                        format!("  {field}"),
                        if i == 3 && !header { muted } else { dim },
                    ));
                }
            }
        };
        let mut cells = vec![Span::styled(
            format!("  {}", cell(&model, name_width - 2, "left")),
            dim,
        )];
        append(&mut cells, &headers, true);
        lines.push(menu_row(cells, width, false, indent, settings));

        let entries = &self.flat_rows;
        let selected = self
            .row_of_pos
            .get(self.selected)
            .copied()
            .unwrap_or_default();
        let budget = self.rows.get().saturating_sub(3).max(3);
        let (start, end, above, below) = scroll_window(entries.len(), selected, budget);
        if above > 0 {
            lines.push(more_note(above, true, settings));
        }
        for (pos, label) in &entries[start..end] {
            let Some(pos) = *pos else {
                if label.is_empty() {
                    lines.push(Line::default());
                } else {
                    let group = clip_visible(&label.to_uppercase(), name_width, "…");
                    lines.push(menu_row(
                        vec![Span::styled(group, accent.bold())],
                        width,
                        false,
                        indent,
                        settings,
                    ));
                }
                continue;
            };
            let index = self.order[pos];
            let name = &self.models[index].display_name;
            let cells = if self.action(index) {
                vec![Span::styled(format!("  {name}"), accent)]
            } else {
                let current = self.active(index);
                let mark = if current {
                    format!("{} ", symbol(settings, "symbols.active", "✓"))
                } else {
                    "  ".into()
                };
                let mut cells = vec![
                    Span::styled(mark, success),
                    Span::styled(
                        cell(name, name_width - 2, "left"),
                        if current { success } else { Style::new() },
                    ),
                ];
                append(&mut cells, &self.fields[index], false);
                cells
            };
            lines.push(menu_row(
                cells,
                width,
                self.selected == pos,
                indent,
                settings,
            ));
        }
        if below > 0 {
            lines.push(more_note(below, false, settings));
        }
        if let Some(error) = &self.error {
            lines.push(Line::styled(
                clip_visible(error, width, "…"),
                color_role(settings, "error"),
            ));
        }
        lines
    }
}
impl Overlay for ModelSelector {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            expand_height: self.options.catalog,
            restore_input_to_bottom: self.options.catalog,
            ..Default::default()
        }
    }
    fn hint(&self) -> &str {
        if self.options.catalog {
            &self.footer
        } else {
            self.footer.trim_start()
        }
    }
    fn hint_follows_body(&self) -> bool {
        self.options.catalog
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn set_viewport(&self, rows: usize, cursor: usize) {
        self.rows.set(rows);
        self.field_cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_lines(width.into())))
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.reset_text)
    }
    fn version(&self) -> Option<Value> {
        Some(json!([self.revision, self.selected, self.rows.get()]))
    }
    fn tick(&mut self, _now: std::time::Instant) -> bool {
        let Some(labels) = self.options.live_group_labels.as_ref() else {
            return false;
        };
        let labels = labels.read();
        if labels.len() != self.groups.len() || *labels == self.groups {
            return false;
        }
        self.groups.clone_from(&labels);
        drop(labels);
        self.rebuild_rows();
        // Keep the initial search index while updating section titles, and
        // avoid changing the selected row when a balance changes under it.
        self.revision = self.revision.wrapping_add(1);
        true
    }
    fn on_text_changed(&mut self, text: &str) {
        if text == self.query {
            return;
        }
        if text.chars().count() >= self.query.chars().count() {
            self.selected = 0
        }
        self.query = text.into();
        self.rebuild()
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        let key = if matches!(event,Some(Event::Key(k)) if k.modifiers.contains(KeyModifiers::CONTROL)&&k.code==KeyCode::Char('p'))
        {
            "ctrl-p"
        } else {
            _normalize_panel_key(key)
        };
        let total = self.order.len();
        match key {
            "ctrl-p" => return self.toggle_pin(),
            "escape" if !self.query.is_empty() => {
                self.query.clear();
                self.reset_text = true;
                self.rebuild()
            }
            "escape" | "c-c" => self.finish(None),
            "enter" => self.finish(self.original(self.selected)),
            "up" if total > 0 => self.selected = (self.selected + total - 1) % total,
            "down" if total > 0 => self.selected = (self.selected + 1) % total,
            "home" => self.selected = 0,
            "end" => self.selected = total.saturating_sub(1),
            "pageup" => self.selected = self.selected.saturating_sub(5),
            "pagedown" => self.selected = (self.selected + 5).min(total.saturating_sub(1)),
            "backspace" if event.is_none() && !self.query.is_empty() => {
                self.query.pop();
                self.rebuild()
            }
            s if event.is_none()
                && s.chars().count() == 1
                && !s.chars().next().unwrap().is_control() =>
            {
                self.query.push_str(s);
                self.selected = 0;
                self.rebuild()
            }
            _ => return false,
        }
        true
    }
}
pub async fn select_api_model_menu(
    models: Vec<ModelConfigurationView>,
    options: ModelMenuOptions,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<Option<usize>, String> {
    if models.is_empty() {
        return Ok(None);
    }
    Ok(ui
        .choose_models(ModelSelector::new(settings, models, options)?)
        .await)
}

#[cfg(test)]
mod menu_cell_tests {
    use super::{cell, clip_cell_text};

    #[test]
    fn clipped_card_cells_pad_before_ellipsis_at_a_wide_glyph_boundary() {
        assert_eq!(clip_cell_text("a界bc", 3, "…"), "a …");
        assert_eq!(clip_cell_text("中文例", 4, "…"), "中 …");
        assert_eq!(clip_cell_text("中文例", 5, "…"), "中文…");
        assert_eq!(clip_cell_text("a界bc", 4, ".."), "a ..");
        assert_eq!(clip_cell_text("中文例", 1, ".."), "");
        assert_eq!(clip_cell_text("中", 2, "…"), "中");
        assert_eq!(cell("a界bc", 3, "left"), "a …");
        assert_eq!(cell("a界bc", 3, "right"), "a …");
        assert_eq!(cell("ab", 4, "right"), "  ab");
    }
}

#[cfg(test)]
mod model_selector_tests {
    use super::*;
    use crate::core::models::primitives::JsonMap;

    struct Settings;
    impl SettingsPort for Settings {
        fn get(&self, _key: &str, default: Value) -> Value {
            default
        }
        fn set_value(&self, _key: &str, _value: Value) -> Result<(), String> {
            Ok(())
        }
        fn set_values(&self, _values: JsonMap) -> Result<(), String> {
            Ok(())
        }
    }

    #[test]
    fn model_search_matches_command_ids_and_unicode_casefold() {
        let models = vec![
            ModelConfigurationView {
                provider_id: "fixture".into(),
                model_id: "g1".into(),
                display_name: "Straße".into(),
                ..Default::default()
            },
            ModelConfigurationView {
                model_id: "__router_manager__".into(),
                display_name: "Model routers".into(),
                ..Default::default()
            },
        ];
        let options = ModelMenuOptions {
            catalog: true,
            group_labels: Some(vec!["Fixture".into(), "Model routers".into()]),
            action_indices: vec![1],
            ..Default::default()
        };
        let mut selector = ModelSelector::new(Arc::new(Settings), models, options).unwrap();
        selector.on_text_changed("STRASSE");
        assert_eq!(selector.original(0), Some(0));
        selector.on_text_changed("manager");
        assert_eq!(selector.original(0), Some(1));
    }

    #[test]
    fn live_usage_updates_the_header_without_moving_the_selection() {
        let models = ["one", "two"].map(|id| ModelConfigurationView {
            provider_id: "fixture".into(),
            model_id: id.into(),
            display_name: id.into(),
            ..Default::default()
        });
        let labels = vec!["Fixture [old]".into(); 2];
        let live = Arc::new(parking_lot::RwLock::new(labels.clone()));
        let options = ModelMenuOptions {
            catalog: true,
            group_labels: Some(labels),
            live_group_labels: Some(live.clone()),
            ..Default::default()
        };
        let mut selector = ModelSelector::new(Arc::new(Settings), models.into(), options).unwrap();
        assert!(selector.handle_key("down", None));
        let selected = selector.original(selector.selected);
        assert_eq!(selected, Some(1));
        assert!(!selector.tick(std::time::Instant::now()));
        live.write().fill("Fixture [new]".into());
        assert!(selector.tick(std::time::Instant::now()));
        assert_eq!(selector.original(selector.selected), selected);
        let rows = selector.render_lines(100);
        assert!(rows.iter().any(|row| row.to_string().contains("[new]")));
        assert!(!selector.tick(std::time::Instant::now()));
    }
}

use crate::{
    application::{
        frontend::session_service::FrontendSessionService, sessions::service::SharedSession,
    },
    core::{models::primitives::JsonMap, ports::frontend_settings::PinnedSessions},
    interfaces::shared::time::format_relative_at,
};
use chrono::{DateTime, Datelike, Local, NaiveDate};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

pub fn _tokens_short(n: i64) -> String {
    if n < 1000 {
        n.to_string()
    } else if n < 1_000_000 {
        format!("{}K", n / 1000)
    } else {
        format!("{:.1}M", n as f64 / 1_000_000.)
    }
}
pub fn _short_ago(ts: f64, now: f64, language: &str) -> String {
    if ts == 0. {
        return "—".into();
    }
    let elapsed = (now - ts).max(0.) as i64;
    match elapsed {
        0..=59 => "now".into(),
        60..=3599 => format!("{} min", elapsed / 60),
        3600..=86399 => format!("{} h", elapsed / 3600),
        86400..=604799 => format!("{} d", elapsed / 86400),
        _ => format_relative_at(ts, now, language).unwrap_or_else(|_| "—".into()),
    }
}
pub fn row_line(cells: Vec<(String, Style)>, width: usize, selected: bool) -> Line<'static> {
    use ratatui::text::Span;
    let mut used = 0;
    let mut spans = vec![];
    for (text, style) in cells {
        if used >= width {
            break;
        }
        let text = clip_visible(&text, width - used, "…");
        used += visible_width(&text);
        let style = if selected { style.bold() } else { style };
        spans.push(Span::styled(text, style))
    }
    Line::from(spans)
}
pub fn section_line(text: &str, right: &str, width: usize) -> Line<'static> {
    let suffix = clip_visible(right, width, "…");
    Line::styled(
        format!(
            "{}{suffix}",
            cell(text, width.saturating_sub(visible_width(&suffix)), "left")
        ),
        Style::new().bold(),
    )
}
pub fn search_line(query: &str, width: usize, placeholder: &str) -> Line<'static> {
    let label = if query.is_empty() { placeholder } else { query };
    Line::styled(
        clip_visible(&format!("⌕ {label}"), width, "…"),
        Style::new().dim(),
    )
}
pub fn _physical_rows(line: &str, term_width: usize) -> usize {
    if term_width == 0 {
        return 1;
    }
    visible_width(&without_sgr(line))
        .div_ceil(term_width)
        .max(1)
}

pub trait SessionCatalogStore: Send + Sync {
    fn delete(&self, id: &str) -> Result<(), String>;
    fn rename(&self, id: &str, title: &str) -> Result<(), String>;
}
pub struct SavedSessionStore {
    pub service: Arc<FrontendSessionService>,
    pub current: Option<SharedSession>,
}
impl SessionCatalogStore for SavedSessionStore {
    fn delete(&self, id: &str) -> Result<(), String> {
        self.service.delete(id)
    }
    fn rename(&self, id: &str, title: &str) -> Result<(), String> {
        if let Some(current) = &self.current {
            let mut session = current.lock();
            if session.id == id {
                session.title = title.into();
                return self.service.save(&mut session);
            }
        }
        let mut session = self
            .service
            .load(id)?
            .ok_or_else(|| format!("Session not found: {id}"))?;
        session.title = title.into();
        self.service.save(&mut session)
    }
}

#[derive(Clone, Default)]
pub struct SessionMenuOptions {
    pub current_id: String,
    pub working_dir: PathBuf,
    pub pinned: Option<Arc<dyn PinnedSessions>>,
    pub service: Option<Arc<dyn SessionCatalogStore>>,
    pub now: Option<f64>,
}
#[derive(Clone, Default, Debug, PartialEq, Eq)]
pub struct SessionNavigation {
    pub show_all: bool,
    pub query: String,
    pub deleted: HashSet<String>,
    pub selected: usize,
}
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub enum SessionAction {
    #[default]
    Cancel,
    Open(usize),
    Rename(usize),
    DeleteCurrent,
    Failed(String),
}
pub type SessionResponse = (SessionAction, SessionNavigation);
pub struct SessionSelector {
    pub settings: Arc<dyn SettingsPort>,
    pub options: SessionMenuOptions,
    pub sessions: Vec<JsonMap>,
    pub navigation: SessionNavigation,
    pub order: Vec<usize>,
    pub pending_delete: Option<usize>,
    pinned: HashSet<String>,
    browse_only: bool,
    now: f64,
    local: Vec<bool>,
    today: NaiveDate,
    response: Option<oneshot::Sender<SessionResponse>>,
    rows: Cell<usize>,
    footer: String,
    revision: usize,
    reset_text: bool,
    finished: bool,
}
fn session_string<'a>(row: &'a JsonMap, key: &str) -> &'a str {
    row.get(key).and_then(Value::as_str).unwrap_or_default()
}
fn updated(row: &JsonMap) -> f64 {
    row.get("updated_at")
        .and_then(Value::as_f64)
        .unwrap_or_default()
}
fn resolve(path: &Path) -> PathBuf {
    if let Ok(path) = path.canonicalize() {
        return path;
    }
    let mut target = PathBuf::new();
    let absolute = std::path::absolute(path).unwrap_or_else(|_| path.into());
    for part in absolute.components() {
        match part {
            std::path::Component::ParentDir => {
                target.pop();
            }
            std::path::Component::CurDir => {}
            _ => target.push(part.as_os_str()),
        }
    }
    target
}
fn words(s: &str) -> Vec<String> {
    use unicode_casefold::UnicodeCaseFold;
    s.case_fold()
        .collect::<String>()
        .split(|c: char| c.is_whitespace() || matches!(c, '/' | '_' | '-' | '.'))
        .filter(|w| !w.is_empty())
        .map(str::to_string)
        .collect()
}
fn fuzzy(title: &str, tokens: &[String]) -> bool {
    if tokens.is_empty() {
        return true;
    }
    let terms = words(title);
    tokens.iter().all(|needle| {
        terms.iter().any(|word| {
            let mut chars = word.chars();
            needle.chars().all(|want| chars.any(|c| c == want))
        })
    })
}
fn local_day(ts: f64) -> Option<NaiveDate> {
    DateTime::from_timestamp(ts as i64, 0).map(|utc| utc.with_timezone(&Local).date_naive())
}
impl SessionSelector {
    pub fn new(
        settings: Arc<dyn SettingsPort>,
        sessions: Vec<JsonMap>,
        options: SessionMenuOptions,
    ) -> Self {
        let pinned = options
            .pinned
            .as_ref()
            .map_or_else(HashSet::new, |p| p.get_pinned());
        let work = resolve(&options.working_dir);
        let local = sessions
            .iter()
            .map(|s| session_string(s, "working_dir"))
            .map(|s| !s.is_empty() && resolve(Path::new(s)) == work)
            .collect();
        let now = options.now.unwrap_or_else(|| {
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs_f64()
        });
        let today = local_day(now).unwrap_or_else(|| Local::now().date_naive());
        let footer = super::overlays::menu_hints(
            settings.as_ref(),
            &[
                ("type", "menu.action_search"),
                ("↑↓", "menu.action_move"),
                ("pgup/pgdn", "menu.action_page"),
                ("enter", "menu.action_open"),
                ("^p", "menu.action_pin"),
                ("^a", "menu.action_other_projects"),
                ("^d", "menu.sessions_delete"),
                ("^r", "menu.sessions_rename"),
                ("esc", "menu.action_close"),
            ],
        );
        let mut selector = Self {
            settings,
            options,
            sessions,
            navigation: Default::default(),
            order: vec![],
            pending_delete: None,
            pinned,
            browse_only: false,
            now,
            local,
            today,
            response: None,
            rows: Cell::new(22),
            footer,
            revision: 0,
            reset_text: false,
            finished: false,
        };
        selector.refilter(0);
        selector.navigation.selected = selector
            .order
            .iter()
            .position(|&i| selector.id(i) == selector.options.current_id)
            .unwrap_or_default();
        selector
    }
    pub(crate) fn browse_only(mut self) -> Self {
        self.browse_only = true;
        self.options.pinned = None; // Keep existing pin markers, not the writer.
        self.options.service = None;
        self.footer = super::overlays::menu_hints(
            self.settings.as_ref(),
            &[
                ("type", "menu.action_search"),
                ("↑↓", "menu.action_move"),
                ("pgup/pgdn", "menu.action_page"),
                ("^a", "menu.action_other_projects"),
                ("esc", "menu.action_close"),
            ],
        );
        self
    }
    pub fn attach(&mut self) -> oneshot::Receiver<SessionResponse> {
        let (tx, rx) = oneshot::channel();
        self.response = Some(tx);
        rx
    }
    fn finish(&mut self, action: SessionAction) {
        if let Some(tx) = self.response.take() {
            let _ = tx.send((action, self.navigation.clone()));
        }
        self.finished = true;
    }
    fn id(&self, index: usize) -> &str {
        session_string(&self.sessions[index], "id")
    }
    fn tr(&self, key: &str) -> String {
        t(&*self.settings, key)
    }
    pub fn title(&self) -> String {
        let mut title = format!(
            "{} · {}/{}",
            self.tr("menu.sessions_title"),
            (self.navigation.selected + 1).min(self.order.len()),
            self.order.len()
        );
        if self.browse_only {
            title.push_str(" · ");
            title.push_str(&self.tr("menu.turn_preview_only"));
        }
        title
    }
    fn group(&self, index: usize) -> usize {
        if self.pinned.contains(self.id(index)) {
            return 0;
        }
        let ts = updated(&self.sessions[index]);
        if ts == 0. {
            return 4;
        }
        let Some(day) = local_day(ts) else { return 4 };
        let delta = (self.today - day).num_days();
        if delta <= 0 {
            1
        } else if delta == 1 {
            2
        } else if delta <= self.today.weekday().num_days_from_monday() as i64 {
            3
        } else {
            4
        }
    }
    fn refilter(&mut self, keep: usize) {
        let tokens = words(&self.navigation.query);
        let mut order = (0..self.sessions.len())
            .filter(|&i| {
                !self.navigation.deleted.contains(self.id(i))
                    && (self.navigation.show_all || self.local[i])
                    && fuzzy(session_string(&self.sessions[i], "title"), &tokens)
            })
            .collect::<Vec<_>>();
        order.sort_by(|&a, &b| {
            self.group(a)
                .cmp(&self.group(b))
                .then_with(|| updated(&self.sessions[b]).total_cmp(&updated(&self.sessions[a])))
        });
        self.order = order;
        self.navigation.selected = keep.min(self.order.len().saturating_sub(1));
        self.revision += 1;
    }
    fn row(&self, index: usize) -> [String; 4] {
        let data = &self.sessions[index];
        let name = session_string(data, "title");
        let title = if name.is_empty() {
            self.tr("menu.untitled_session")
        } else {
            name.to_string()
        };
        let time = _short_ago(
            updated(data),
            self.now,
            &Localization::new(&*self.settings).get_lang(),
        );
        let tokens = _tokens_short(
            data.get("cumulative_tokens")
                .or_else(|| data.get("tokens"))
                .and_then(Value::as_i64)
                .unwrap_or_default(),
        );
        let folder = if self.navigation.show_all {
            session_string(data, "working_dir")
                .trim_end_matches('/')
                .rsplit('/')
                .next()
                .unwrap_or_default()
                .to_string()
        } else {
            String::new()
        };
        [title, time, tokens, folder]
    }
    pub fn items(&self) -> Vec<MenuItem> {
        self.order
            .iter()
            .map(|&i| {
                let [label, when, tokens, hint] = self.row(i);
                MenuItem {
                    label,
                    hint,
                    value: format!("{when}  {tokens}"),
                }
            })
            .collect()
    }
    fn action(&mut self, key: &str) -> Result<bool, String> {
        let selected = self.navigation.selected;
        let Some(index) = self.order.get(selected).copied() else {
            return Ok(false);
        };
        let id = self.id(index).to_string();
        match key {
            "ctrl-p" if self.options.pinned.is_some() && !id.is_empty() => {
                let pinned = self.options.pinned.as_ref().unwrap();
                pinned.toggle(&id)?;
                self.pinned = pinned.get_pinned();
                self.refilter(0);
            }
            "ctrl-r" if self.options.service.is_some() => self.finish(SessionAction::Rename(index)),
            "ctrl-d" if self.options.service.is_some() => {
                if self.pending_delete != Some(index) {
                    self.pending_delete = Some(index);
                    self.revision += 1;
                    return Ok(true);
                }
                self.pending_delete = None;
                if id == self.options.current_id {
                    self.finish(SessionAction::DeleteCurrent)
                } else {
                    self.options.service.as_ref().unwrap().delete(&id)?;
                    self.navigation.deleted.insert(id.clone());
                    if let Some(pinned) = self
                        .options
                        .pinned
                        .as_ref()
                        .filter(|_| self.pinned.contains(&id))
                    {
                        pinned.toggle(&id)?;
                        self.pinned = pinned.get_pinned();
                    }
                    self.refilter(selected);
                }
            }
            _ => return Ok(false),
        }
        Ok(true)
    }
    pub fn render_lines(&self, width: usize) -> Vec<Line<'static>> {
        use super::overlays::{catalog_frame, color_role, menu_row, search_surface};
        use ratatui::{style::Color, text::Span};
        let settings = self.settings.as_ref();
        let outer = width.max(4);
        let width = outer - 4;
        let height = self.rows.get().saturating_sub(3).max(3);
        let budget = height.saturating_sub(6).max(1);
        let dim = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent");
        let mut search = search_surface(
            &self.navigation.query,
            self.navigation.query.chars().count(),
            &self.tr("menu.sessions_search_placeholder"),
            width,
            settings,
        );
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2) as usize;
        let row_indent = settings
            .get("spacing.menu_row_indent", 4.into())
            .as_u64()
            .unwrap_or(4) as usize;
        // The native search primitive uses the default two-cell inset. Keep
        // configured menu indentation for this source panel.
        if indent != 2 && !search.spans.is_empty() {
            search.spans[0] = Span::raw(" ".repeat(indent.min(width)));
            if let Some(fill) = search.spans.last_mut() {
                let n = fill.width().saturating_add(2).saturating_sub(indent);
                fill.content = " ".repeat(n).into();
            }
        }
        let mut lines = vec![search, Line::default()];
        if self.order.is_empty() {
            lines.push(Line::styled(
                format!("  {}", self.tr("common.no_data")),
                dim,
            ));
            return catalog_frame(&self.title(), "", lines, outer, height, settings);
        }
        let labels = [
            "menu.sessions_pinned",
            "menu.sessions_today",
            "menu.sessions_yesterday",
            "menu.sessions_week",
            "menu.sessions_earlier",
        ];
        let headers = [
            self.tr("menu.sessions_column_time"),
            self.tr("menu.sessions_column_tokens"),
            if self.navigation.show_all {
                self.tr("menu.sessions_column_project")
            } else {
                String::new()
            },
        ];
        let mut widths = headers.each_ref().map(|s| visible_width(s));
        let mut entries = Vec::new();
        let mut selected_row = 0;
        let mut previous = None;
        let rows = self.order.iter().map(|&i| self.row(i)).collect::<Vec<_>>();
        for (pos, &index) in self.order.iter().enumerate() {
            let group = self.group(index);
            if previous != Some(group) {
                entries.push((None, group));
                previous = Some(group)
            }
            if pos == self.navigation.selected {
                selected_row = entries.len()
            }
            entries.push((Some(pos), index));
            for k in 0..3 {
                widths[k] = widths[k].max(visible_width(&rows[pos][k + 1]))
            }
        }
        widths[2] = widths[2].min(16);
        let title_cap = rows
            .iter()
            .map(|row| visible_width(&row[0]))
            .max()
            .unwrap_or(8)
            .max(8);
        let mut available = width.saturating_sub(row_indent + 4);
        for k in 0..3 {
            let used = widths
                .iter()
                .filter(|&&w| w > 0)
                .map(|w| *w + 2)
                .sum::<usize>();
            if available.saturating_sub(used) >= 18 || k == 2 {
                available = available.saturating_sub(used).min(title_cap).max(8);
                break;
            }
            widths[k] = 0;
        }
        let fields = |cols: &[String]| {
            cols.iter()
                .zip(widths)
                .enumerate()
                .filter(|(_, (_, w))| *w > 0)
                .map(|(i, (s, w))| {
                    format!("  {}", cell(s, w, if i == 2 { "left" } else { "right" }))
                })
                .collect::<String>()
        };
        lines.push(Line::styled(
            format!("{}{}", " ".repeat(indent + 4 + available), fields(&headers)),
            dim,
        ));
        let start = selected_row
            .saturating_sub(budget / 2)
            .min(entries.len().saturating_sub(budget));
        if start > 0 && start != selected_row && entries[start].0.is_some() && budget > 1 {
            entries[start] = (None, self.group(entries[start].1))
        }
        for &(position, index) in entries.iter().skip(start).take(budget) {
            let Some(pos) = position else {
                lines.push(Line::styled(
                    format!("  {}", self.tr(labels[index])),
                    accent.bold(),
                ));
                continue;
            };
            let current = self.id(index) == self.options.current_id;
            let success = color_role(settings, "success");
            let selected = pos == self.navigation.selected;
            let delete = selected && self.pending_delete == Some(index);
            let name = &rows[pos][0];
            let title = if delete {
                format!("{} {name}", self.tr("menu.sessions_delete_confirm"))
            } else {
                name.clone()
            };
            let marker = if current {
                format!(
                    "{} ",
                    super::overlays::symbol(settings, "symbols.active", "✓")
                )
            } else {
                "  ".into()
            };
            let cells = vec![
                Span::styled(marker, success),
                Span::styled(
                    cell(&title, available, "left"),
                    if current { success } else { Style::new() },
                ),
                Span::styled(fields(&rows[pos][1..3]), dim),
            ];
            let mut cells = cells;
            if widths[2] > 0 {
                cells.push(Span::styled(
                    format!("  {}", cell(&rows[pos][3], widths[2], "left")),
                    color_role(settings, "muted"),
                ));
            }
            let mut line = menu_row(cells, width, selected, indent, settings);
            if delete {
                line.style.bg = Some(Color::Rgb(92, 32, 32));
            }
            lines.push(line);
        }
        catalog_frame(&self.title(), "", lines, outer, height, settings)
    }
}
impl Overlay for SessionSelector {
    fn is_passive_preview(&self) -> bool {
        self.browse_only
    }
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
    fn hint(&self) -> &str {
        &self.footer
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.rows.set(rows)
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_lines(width.into())))
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.reset_text)
    }
    fn version(&self) -> Option<Value> {
        Some(json!([
            self.revision,
            self.navigation.selected,
            self.pending_delete,
            self.rows.get()
        ]))
    }
    fn on_text_changed(&mut self, text: &str) {
        if text != self.navigation.query {
            let keep = if text.chars().count() < self.navigation.query.chars().count() {
                self.navigation.selected
            } else {
                0
            };
            self.pending_delete = None;
            self.navigation.query = text.into();
            self.refilter(keep)
        }
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        let key = match event {
            Some(Event::Key(k)) if k.modifiers.contains(KeyModifiers::CONTROL) => match k.code {
                KeyCode::Char('a') => "ctrl-a",
                KeyCode::Char('p') => "ctrl-p",
                KeyCode::Char('r') => "ctrl-r",
                KeyCode::Char('d') => "ctrl-d",
                _ => key,
            },
            _ => match key {
                "c-a" => "ctrl-a",
                "c-p" => "ctrl-p",
                "c-d" => "ctrl-d",
                "c-r" => "ctrl-r",
                _ => _normalize_panel_key(key),
            },
        };
        if key != "ctrl-d" {
            self.pending_delete = None
        }
        let n = self.order.len();
        let current = self.navigation.selected;
        match key {
            "escape" if !self.navigation.query.is_empty() => {
                self.navigation.query.clear();
                self.reset_text = true;
                self.refilter(current)
            }
            "escape" | "c-c" => self.finish(SessionAction::Cancel),
            "enter" | "ctrl-p" | "ctrl-d" | "ctrl-r" if self.browse_only => {}
            "enter" if n == 0 => {}
            "enter" => self.finish(
                self.order
                    .get(current)
                    .copied()
                    .map(SessionAction::Open)
                    .unwrap_or_default(),
            ),
            "ctrl-a" => {
                self.navigation.show_all = !self.navigation.show_all;
                self.refilter(0)
            }
            "ctrl-d" | "ctrl-p" | "ctrl-r" => match self.action(key) {
                Ok(done) => return done,
                Err(e) => self.finish(SessionAction::Failed(e)),
            },
            "up" if n > 0 => self.navigation.selected = (current + n - 1) % n,
            "down" if n > 0 => self.navigation.selected = (current + 1) % n,
            "home" => self.navigation.selected = 0,
            "end" => self.navigation.selected = n.saturating_sub(1),
            "pageup" => self.navigation.selected = current.saturating_sub(5),
            "pagedown" => self.navigation.selected = (current + 5).min(n.saturating_sub(1)),
            "backspace" if event.is_none() => {
                self.navigation.query.pop();
                self.refilter(current)
            }
            s if event.is_none()
                && s.chars().count() == 1
                && !s.chars().next().unwrap().is_control() =>
            {
                self.navigation.query.push_str(s);
                self.refilter(0)
            }
            _ => return false,
        }
        true
    }
}

pub async fn select_session_menu(
    mut sessions: Vec<JsonMap>,
    options: SessionMenuOptions,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<Option<isize>, String> {
    if sessions.is_empty() {
        return Ok(None);
    }
    let mut navigation = None;
    loop {
        let mut selector =
            SessionSelector::new(settings.clone(), sessions.clone(), options.clone());
        if let Some(saved) = navigation.take() {
            selector.navigation = saved;
            selector.refilter(selector.navigation.selected)
        }
        let (action, nav) = ui.choose_sessions(selector).await;
        match action {
            SessionAction::Cancel => return Ok(None),
            SessionAction::DeleteCurrent => return Ok(Some(-1)),
            SessionAction::Open(index) => return Ok(Some(index as isize)),
            SessionAction::Failed(e) => return Err(e),
            SessionAction::Rename(index) => {
                let item = sessions
                    .get_mut(index)
                    .ok_or("Session index out of range")?;
                let initial = session_string(item, "title").to_owned();
                let title = crate::interfaces::cli::commands::menus::params::ask_setting(
                    ui,
                    settings.clone(),
                    t(&*settings, "menu.sessions_rename_prompt"),
                    initial,
                    None,
                )
                .await;
                if let Some(title) = title {
                    let id = session_string(item, "id").to_string();
                    let store = options
                        .service
                        .clone()
                        .ok_or("Session store is unavailable")?;
                    let name = title.clone();
                    tokio::task::spawn_blocking(move || store.rename(&id, &name))
                        .await
                        .map_err(|e| e.to_string())??;
                    item.insert("title".into(), title.into());
                }
                navigation = Some(nav);
            }
        }
    }
}

use super::{
    _keyreader::{wait_for_key, RawMode},
    configuration::legacy_read::current_ui_settings,
    terminal::{bind_terminal_background, TerminalBackground},
};
use crossterm::event::KeyEvent;
use std::{
    future::Future,
    io::{self, IsTerminal, Write},
};
/// A synchronous widget may borrow a shell, but a startup selector does not
/// need to create a Shell or acquire the shell's event reader.
pub trait UiMenuShell {
    fn event_loop(&self) -> Option<tokio::runtime::Handle> {
        None
    }
    fn erase(&self) {}
    fn invalidate(&self) {}
    fn overlay_budget(&self) -> usize;
    fn output_width(&self) -> Option<usize>;
}
pub fn _shell_loop(shell: Option<&dyn UiMenuShell>) -> Option<tokio::runtime::Handle> {
    shell.and_then(|s| s.event_loop())
}
pub fn _drive_without_loop<F: Future>(widget: F) -> Result<F::Output, String> {
    use futures::FutureExt;
    widget
        .now_or_never()
        .ok_or_else(|| "widget suspended without an available event loop".into())
}
pub fn _run_detached<F: Future>(
    widget: F,
    shell: Option<&dyn UiMenuShell>,
) -> Result<F::Output, String> {
    struct Paint<'a>(Option<&'a dyn UiMenuShell>);
    impl Drop for Paint<'_> {
        fn drop(&mut self) {
            if let Some(s) = self.0 {
                s.invalidate();
            }
        }
    }
    if let Some(s) = shell {
        s.erase();
    }
    let _restore = Paint(shell);
    _drive_without_loop(widget)
}
pub fn run_ui_sync<F: Future>(
    widget: F,
    shell: Option<&dyn UiMenuShell>,
) -> Result<F::Output, String> {
    if tokio::runtime::Handle::try_current().is_ok() {
        return _run_detached(widget, shell);
    }
    if let Some(handle) = _shell_loop(shell) {
        return Ok(handle.block_on(widget));
    }
    Ok(tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?
        .block_on(widget))
}
pub fn overlay_rows(reserve: usize, shell: Option<&dyn UiMenuShell>) -> usize {
    let total = shell.map(|s| s.overlay_budget()).unwrap_or_else(|| {
        (crossterm::terminal::size().unwrap_or((80, 24)).1 as usize).saturating_sub(8)
    });
    total.saturating_sub(reserve).max(1)
}
pub fn render_width(default: usize, shell: Option<&dyn UiMenuShell>) -> usize {
    shell
        .and_then(|s| s.output_width())
        .or_else(|| crossterm::terminal::size().ok().map(|(w, _)| w as usize))
        .unwrap_or(default)
        .max(24)
}
fn without_sgr(s: &str) -> std::borrow::Cow<'_, str> {
    if !s.contains("\x1b[") {
        return s.into();
    }
    let mut clean = String::with_capacity(s.len());
    let mut rest = s;
    while let Some((head, body)) = rest.split_once("\x1b[") {
        clean.push_str(head);
        if let Some(i) = body.bytes().position(|b| (0x40..=0x7e).contains(&b)) {
            rest = &body[i + 1..];
        } else {
            rest = body;
            break;
        }
    }
    clean.push_str(rest);
    clean.into()
}
pub fn clear_lines(n: usize) -> io::Result<()> {
    _clear_stream_lines(&mut io::stdout(), n)
}
pub fn _clear_stream_lines(stream: &mut impl Write, n: usize) -> io::Result<()> {
    write!(stream, "\r\x1b[2K")?;
    for _ in 1..n {
        write!(stream, "\x1b[A\x1b[2K")?;
    }
    stream.flush()
}
pub fn _move_up_and_overwrite(
    stream: &mut impl Write,
    new_content: &str,
    prev_lines: usize,
) -> io::Result<usize> {
    let width = crossterm::terminal::size().unwrap_or((80, 24)).0 as usize;
    write!(stream, "\x1b[?25l\r")?;
    for _ in 1..prev_lines {
        write!(stream, "\x1b[A")?;
    }
    let logical = new_content.split_terminator('\n').collect::<Vec<_>>();
    let new_lines = logical
        .iter()
        .map(|s| _physical_rows(s, width))
        .sum::<usize>()
        .max(1);
    for (i, line) in logical.iter().enumerate() {
        write!(stream, "\r{line}\x1b[K")?;
        if i + 1 < logical.len() {
            for _ in 0.._physical_rows(line, width) {
                write!(stream, "\x1b[B")?;
            }
        }
    }
    for _ in new_lines..prev_lines {
        write!(stream, "\x1b[B\r\x1b[2K")?;
    }
    for _ in new_lines..prev_lines {
        write!(stream, "\x1b[A")?;
    }
    write!(stream, "\x1b[?25h")?;
    stream.flush()?;
    Ok(new_lines)
}
struct DirectScreen {
    output: io::Stdout,
    rows: usize,
    background: Option<TerminalBackground<io::Stdout>>,
}
impl DirectScreen {
    fn show(content: &str, with_bg: bool) -> io::Result<Self> {
        let mut output = io::stdout();
        let width = crossterm::terminal::size().unwrap_or((80, 24)).0 as usize;
        // The synchronous selector initially counts logical lines. Direct
        // preview panels and subsequent redraws count physical screen rows.
        let rows = if with_bg {
            content.split('\n').map(|s| _physical_rows(s, width)).sum()
        } else {
            content.split('\n').count()
        };
        if with_bg {
            write!(output, "\x1b[?25l")?;
        }
        let screen = Self {
            output,
            rows,
            background: with_bg
                .then(|| bind_terminal_background(io::stdout(), true, true, true))
                .flatten(),
        };
        // The direct panel runs in raw mode, where LF alone does not imply CR.
        write!(&screen.output, "{}", content.replace('\n', "\r\n"))?;
        (&screen.output).flush()?;
        Ok(screen)
    }
    fn update(&mut self, content: &str) -> io::Result<()> {
        self.rows = _move_up_and_overwrite(&mut self.output, content, self.rows)?;
        Ok(())
    }
}
impl Drop for DirectScreen {
    fn drop(&mut self) {
        if let Some(bg) = self.background.as_mut() {
            let _ = bg.restore();
        }
        let _ = _clear_stream_lines(&mut self.output, self.rows);
        let _ = write!(self.output, "\x1b[?25h");
        let _ = self.output.flush();
    }
}
fn navigate_direct(key: KeyCode, selected: usize, total: usize) -> usize {
    match key {
        KeyCode::Up => (selected + total - 1) % total,
        KeyCode::Down => (selected + 1) % total,
        KeyCode::Home => 0,
        KeyCode::End => total - 1,
        KeyCode::PageUp => selected.saturating_sub(5),
        KeyCode::PageDown => (selected + 5).min(total - 1),
        _ => selected,
    }
}
/// Original synchronous selector semantics. A negative choice encodes
/// "previous step" and includes the row selected on the departing step.
pub fn select_menu(
    items: &[JsonMap],
    current: i64,
    title: &str,
    allow_back: bool,
    allow_forward: bool,
) -> io::Result<Option<i64>> {
    if items.is_empty() || !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Ok(None);
    }
    let data = current_ui_settings();
    let tr = |key: &str| t(&*data, key);
    let theme = |path: &str, fallback: &str| {
        data.get(path, fallback.into())
            .as_str()
            .unwrap_or(fallback)
            .to_string()
    };
    let sgr = |role: &str, bg: bool, default: &str| {
        crate::infrastructure::configuration::ui::rgb(&theme(&format!("colors.{role}"), default))
            .map(|[r, g, b]| format!("\x1b[{};2;{r};{g};{b}m", if bg { 48 } else { 38 }))
            .unwrap_or_default()
    };
    let style =
        |name| super::configuration::themes::ansi_style(name, Some(&*data)).unwrap_or_default();
    let strong = style("strong");
    let secondary = style("secondary");
    let accent = sgr("accent", false, "#82aaff");
    let success = sgr("success", false, "#86d68c");
    let fg = sgr("fg_primary", false, "#ffffff");
    let bg = sgr("bg_select", true, "#37475f");
    let prompt = theme("symbols.prompt", "›");
    let back = theme("menu_icons.back", "✓");
    let separator = theme("symbols.separator", " · ");
    let mut hints = vec![tr("menu.card_select"), tr("menu.card_confirm")];
    if let Some(step) = match (allow_back, allow_forward) {
        (true, true) => Some("menu.hint_steps"),
        (true, false) => Some("menu.hint_prev_step"),
        (false, true) => Some("menu.hint_next_step"),
        _ => None,
    } {
        hints.push(tr(step));
    }
    hints.push(tr("menu.card_cancel"));
    let hint = format!("  {secondary}{}\x1b[0m", hints.join(&separator));
    let render = |selected: usize| {
        let mut lines = Vec::new();
        if !title.is_empty() {
            lines.push(if title.contains('\x1b') {
                format!("  {title}")
            } else {
                format!("  {secondary}{title}\x1b[0m")
            });
        }
        for (i, item) in items.iter().enumerate() {
            let label = item
                .get("label")
                .and_then(Value::as_str)
                .unwrap_or_default();
            let detail = item.get("hint").and_then(Value::as_str).unwrap_or_default();
            let mut line = if i == selected {
                format!("  {strong}{accent}{prompt}\x1b[0m{bg}{strong}{fg} {label}\x1b[0m")
            } else {
                format!("     {label}")
            };
            if !detail.is_empty() {
                if i == selected {
                    line.push_str(&format!("  {bg}{strong}{fg}{detail}\x1b[0m"));
                } else {
                    line.push_str(&format!("  {secondary}{detail}\x1b[0m"));
                }
            }
            if item.get("active") == Some(&Value::Bool(true)) {
                line.push_str(&format!("  {success}{back}\x1b[0m"));
            }
            lines.push(line);
        }
        lines.push(hint.clone());
        lines.join("\n")
    };
    let mut choice = DirectSelection::new(items.len(), current, allow_back, allow_forward);
    let _mode = RawMode::enter()?;
    let mut screen = DirectScreen::show(&render(choice.selected), false)?;
    while let Some(key) = wait_for_key(None)? {
        let old = choice.selected;
        if let Some(result) = choice.key(key) {
            return Ok(result);
        }
        if old != choice.selected {
            screen.update(&render(choice.selected))?;
        }
    }
    Ok(None)
}
pub struct DirectSelection {
    pub selected: usize,
    count: usize,
    allow_back: bool,
    allow_forward: bool,
}
impl DirectSelection {
    pub fn new(count: usize, current: i64, allow_back: bool, allow_forward: bool) -> Self {
        Self {
            selected: current.clamp(0, count.saturating_sub(1) as i64) as usize,
            count,
            allow_back,
            allow_forward,
        }
    }
    /// None means continue, Some(None) cancels, Some(Some(i)) commits.
    pub fn key(&mut self, key: crossterm::event::KeyEvent) -> Option<Option<i64>> {
        if self.count == 0 {
            return Some(None);
        }
        let selected = self.selected as i64;
        match key.code {
            KeyCode::Esc | KeyCode::Char('q' | 'Q') => return Some(None),
            KeyCode::Char('c' | 'd') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                return Some(None)
            }
            KeyCode::Enter => return Some(Some(selected)),
            KeyCode::Left if self.allow_back => return Some(Some(-(selected + 2))),
            KeyCode::Right if self.allow_forward => return Some(Some(selected)),
            KeyCode::Char(c) if ('1'..='9').contains(&c) => {
                let i = (c as u8 - b'1') as usize;
                if i < self.count {
                    return Some(Some(i as i64));
                }
            }
            _ => {
                let code = match key.code {
                    KeyCode::Char('j') => KeyCode::Down,
                    KeyCode::Char('k') => KeyCode::Up,
                    k => k,
                };
                self.selected = navigate_direct(code, self.selected, self.count);
            }
        }
        None
    }
}
/// Before the shell owns stdin the OSC reply must be filtered before any key
/// decoder can mistake it for Escape. Preserve incomplete key sequences across
/// reads and flush a lone Escape after the same 0.5s as the original panel.
#[cfg(unix)]
fn direct_keys(
    background: &mut Option<TerminalBackground<io::Stdout>>,
    buffer: &mut String,
) -> io::Result<Option<Vec<KeyEvent>>> {
    use std::io::Read;
    let mut descriptor = libc::pollfd {
        fd: libc::STDIN_FILENO,
        events: libc::POLLIN,
        revents: 0,
    };
    #[allow(unsafe_code)]
    // SAFETY: descriptor is the sole valid pollfd and is borrowed only by poll.
    let events = unsafe { libc::poll(&mut descriptor, 1, 500) };
    if events < 0 {
        let err = io::Error::last_os_error();
        if err.kind() == io::ErrorKind::Interrupted {
            return Ok(Some(vec![]));
        }
        return Err(err);
    }
    if events == 0 {
        if let Some(bg) = background {
            bg.flush(|s| buffer.push_str(s));
        }
    } else {
        let mut raw = [0u8; 1024];
        let len = io::stdin().read(&mut raw)?;
        if len == 0 {
            return Ok(None);
        }
        let text = String::from_utf8_lossy(&raw[..len]);
        if let Some(bg) = background {
            bg.feed(&text, |s| buffer.push_str(s));
        } else {
            buffer.push_str(&text);
        }
    }
    let sequences = [
        ("\x1b[A", KeyCode::Up),
        ("\x1b[B", KeyCode::Down),
        ("\x1bOA", KeyCode::Up),
        ("\x1bOB", KeyCode::Down),
        ("\x1b[D", KeyCode::Left),
        ("\x1b[C", KeyCode::Right),
        ("\x1b[H", KeyCode::Home),
        ("\x1b[F", KeyCode::End),
        ("\x1bOH", KeyCode::Home),
        ("\x1bOF", KeyCode::End),
        ("\x1b[1~", KeyCode::Home),
        ("\x1b[4~", KeyCode::End),
        ("\x1b[5~", KeyCode::PageUp),
        ("\x1b[6~", KeyCode::PageDown),
    ];
    let mut keys = vec![];
    while !buffer.is_empty() {
        if let Some((prefix, code)) = sequences.iter().find(|(s, _)| buffer.starts_with(s)) {
            buffer.drain(..prefix.len());
            keys.push(KeyEvent::new(*code, KeyModifiers::NONE));
            continue;
        }
        if events != 0
            && sequences
                .iter()
                .any(|(s, _)| s.starts_with(buffer.as_str()))
        {
            break;
        }
        let key = match buffer.remove(0) {
            '\x1b' | '\u{3}' | '\u{4}' => KeyCode::Esc,
            '\r' | '\n' => KeyCode::Enter,
            c => KeyCode::Char(c),
        };
        keys.push(KeyEvent::new(key, KeyModifiers::NONE));
    }
    Ok(Some(keys))
}
#[cfg(not(unix))]
fn direct_keys(
    _: &mut Option<TerminalBackground<io::Stdout>>,
    _: &mut String,
) -> io::Result<Option<Vec<KeyEvent>>> {
    wait_for_key(None).map(|event| event.map(|k| vec![k]))
}
pub fn _panel_menu_direct(
    render_fn: &dyn Fn(i64) -> String,
    hint_text: &str,
    total: i64,
    initial_selected: i64,
    background_fn: &dyn Fn(i64) -> String,
) -> io::Result<Option<i64>> {
    if total <= 0 || !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        return Ok(None);
    }
    let mut selected = initial_selected.clamp(0, total - 1) as usize;
    let render = |i: usize| format!("{}\n  {hint_text}", render_fn(i as i64));
    let _mode = RawMode::enter()?;
    let mut screen = DirectScreen::show(&render(selected), true)?;
    if let Some(bg) = screen.background.as_mut() {
        bg.update(&background_fn(selected as i64), None)?;
    }
    let mut pending = String::new();
    while let Some(keys) = direct_keys(&mut screen.background, &mut pending)? {
        let previous = selected;
        for press in keys {
            let key = match press.code {
                KeyCode::Esc | KeyCode::Char('q' | 'Q') => return Ok(None),
                KeyCode::Char('c' | 'd') if press.modifiers.contains(KeyModifiers::CONTROL) => {
                    return Ok(None)
                }
                KeyCode::Enter => return Ok(Some(selected as i64)),
                KeyCode::Char('k') => KeyCode::Up,
                KeyCode::Char('j') => KeyCode::Down,
                code => code,
            };
            selected = navigate_direct(key, selected, total as usize);
        }
        if let Some(bg) = screen.background.as_mut() {
            bg.update(&background_fn(selected as i64), None)?;
        }
        if previous != selected {
            screen.update(&render(selected))?;
        }
    }
    Ok(None)
}
