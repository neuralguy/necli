use super::{
    overlay::{Overlay, OverlayProperties},
    rendering::Renderable,
    text_layout::clip_visible,
};
use crate::interfaces::cli::commands::definitions::contracts::{MenuItem, TextValidator};
use crossterm::event::{Event, KeyCode, KeyModifiers};
use ratatui::text::{Line, Text};
use std::collections::BTreeSet;
use tokio::sync::oneshot;
use unicode_segmentation::UnicodeSegmentation;

/// Translate old dim styling into the configured semantic foreground.
pub fn role_fg(
    role: &str,
    settings: Option<&dyn crate::core::ports::settings::SettingsPort>,
) -> Result<String, String> {
    let role = if role == "dim" { "dim_text" } else { role };
    let color = super::configuration::themes::t(role, settings)?;
    Ok(format!(
        "\x1b[{}m",
        super::configuration::themes::ansi_24bit(&color)?
    ))
}
pub fn scroll_window(total: usize, selected: usize, budget: usize) -> (usize, usize, usize, usize) {
    if total == 0 || budget == 0 {
        return (0, 0, 0, 0);
    }
    if total <= budget {
        return (0, total, 0, 0);
    }
    let mut slots = budget.saturating_sub(1).max(1);
    let mut start = selected.saturating_sub(slots / 2).min(total - slots);
    if start > 0 && start + slots < total && budget > 2 {
        // A second status row is needed only for a middle page.
        slots = budget - 2;
        start = selected.saturating_sub(slots / 2).min(total - slots);
    }
    let end = (start + slots).min(total);
    (start, end, start, total - end)
}

use super::text_layout::visible_width;
use crate::core::ports::settings::SettingsPort;
use ratatui::{
    style::{Color, Style, Stylize},
    text::Span,
};
use std::sync::Arc;

pub(crate) fn color_role(settings: &dyn SettingsPort, key: &str) -> Style {
    settings
        .get(&format!("colors.{key}"), serde_json::Value::Null)
        .as_str()
        .and_then(crate::infrastructure::configuration::ui::rgb)
        .map_or_else(Style::default, |[r, g, b]| {
            Style::default().fg(Color::Rgb(r, g, b))
        })
}
/// One muted hairline, like the grouped actions in the Mentor settings card.
pub(crate) fn menu_group_divider(width: usize, settings: &dyn SettingsPort) -> Line<'static> {
    Line::styled("─".repeat(width), color_role(settings, "muted"))
}

/// Blank spacers keep their geometry. A filter may leave only an action suffix;
/// in that case the now-leading divider is no longer between groups.
pub(crate) fn menu_item_divider(
    item: &MenuItem,
    position: usize,
    row_count: usize,
    width: usize,
    settings: &dyn SettingsPort,
) -> Line<'static> {
    if item.is_spacer() || position == 0 || position + 1 >= row_count {
        Line::default()
    } else {
        menu_group_divider(width, settings)
    }
}

pub(crate) fn symbol(settings: &dyn SettingsPort, key: &str, fallback: &str) -> String {
    settings
        .get(key, fallback.into())
        .as_str()
        .unwrap_or(fallback)
        .to_owned()
}
pub(crate) fn localize(settings: &dyn SettingsPort, key: &str) -> String {
    crate::interfaces::shared::localization::Localization::new(settings)
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
pub(crate) fn menu_hints(settings: &dyn SettingsPort, pairs: &[(&str, &str)]) -> String {
    let chunks = pairs
        .iter()
        .map(|(key, action)| format!("{key} {}", localize(settings, action)))
        .collect::<Vec<_>>();
    format!(
        "  {}",
        chunks.join(&symbol(settings, "symbols.separator", " · "))
    )
}

/// Rich's row geometry with native spans, so focus doesn't invert role colors.
pub(crate) fn menu_row(
    cells: Vec<Span<'static>>,
    width: usize,
    selected: bool,
    indent: usize,
    settings: &dyn SettingsPort,
) -> Line<'static> {
    let room = width.saturating_sub(1);
    let marker = if selected {
        symbol(settings, "symbols.prompt", "❯")
    } else {
        " ".into()
    };
    let lead = format!("{}{marker} ", " ".repeat(indent.min(room)));
    let accent = color_role(settings, "accent");
    let style = if selected {
        let surface = color_role(settings, "bg_select").fg.unwrap_or(Color::Reset);
        color_role(settings, "fg_primary").bg(surface).bold()
    } else {
        color_role(settings, "fg_primary")
    };
    let mut spans = vec![Span::styled(
        clip_visible(&lead, room, ""),
        if selected {
            accent.bold()
        } else {
            Style::default().bold()
        },
    )];
    let mut used = spans[0].width();
    for span in cells {
        if used >= room {
            break;
        }
        let text = clip_visible(&span.content, room - used, "…");
        used += visible_width(&text);
        spans.push(Span::styled(text, span.style));
    }
    if selected && room > used {
        spans.push(Span::raw(" ".repeat(room - used)));
    }
    Line::from(spans).style(style)
}

fn text_around_cursor(query: &str, cursor: usize, width: usize, tail: &str) -> (String, String) {
    let position = query
        .char_indices()
        .nth(cursor)
        .map_or(query.len(), |(i, _)| i);
    let (before, after) = query.split_at(position);
    let room = width.saturating_sub(1);
    let left = visible_width(before);
    let right = visible_width(after);
    if left + right <= room {
        return (before.into(), after.into());
    }
    let mut after_width = right.min((room / 3).max(2)).min(room);
    let before_width = left.min(room - after_width);
    after_width = room - before_width;
    let prefix = if left <= before_width {
        before.to_owned()
    } else if let Some(mut space) = before_width.checked_sub(visible_width(tail)) {
        let mut start = before.len();
        for (index, g) in before.grapheme_indices(true).rev() {
            let Some(remaining) = space.checked_sub(visible_width(g)) else {
                break;
            };
            space = remaining;
            start = index;
        }
        format!("{tail}{}", &before[start..])
    } else {
        String::new()
    };
    (prefix, clip_visible(after, after_width, tail))
}

// CardMenu.search_line does not pass the edit cursor to input_line:
// the visual caret stays at the end even when Left moved the edit point.
// TextOverlay instead passes the exact edit cursor to input_surface.
pub(crate) fn search_surface(
    query: &str,
    cursor: usize,
    placeholder: &str,
    width: usize,
    settings: &dyn SettingsPort,
) -> Line<'static> {
    input_surface(
        query,
        cursor,
        placeholder,
        width,
        &symbol(settings, "menu_icons.search", "⌕"),
        settings,
    )
}

pub(crate) fn input_surface(
    query: &str,
    cursor: usize,
    placeholder: &str,
    width: usize,
    icon: &str,
    settings: &dyn SettingsPort,
) -> Line<'static> {
    if width < 7 {
        return Line::raw(clip_visible(query, width, ""));
    }
    let indent = settings
        .get("spacing.menu_indent", 2.into())
        .as_u64()
        .unwrap_or(2)
        .min(width as u64) as usize;
    let field_width = width.saturating_sub(indent + 1).max(8);
    let tail = symbol(settings, "symbols.ellipsis", "…");
    let base = Style::default().bg(color_role(settings, "bg_code").fg.unwrap_or(Color::Reset));
    let edge = symbol(settings, "symbols.input_edge", "▎");
    let caret = symbol(settings, "symbols.input_cursor", "▌");
    let prefix = format!("{edge} {icon} ");
    let text_room = field_width.saturating_sub(visible_width(&prefix) + visible_width(&caret));
    let mut parts = vec![
        Span::raw(" ".repeat(indent)),
        Span::styled(edge, base.patch(color_role(settings, "accent")).bold()),
        Span::styled(
            format!(" {icon} "),
            base.patch(color_role(settings, "dim_alt")),
        ),
    ];
    if query.is_empty() {
        parts.push(Span::styled(
            caret,
            base.patch(color_role(settings, "accent")),
        ));
        let hint = clip_visible(placeholder, text_room.saturating_sub(2), &tail);
        let hint = if hint.is_empty() {
            hint
        } else {
            format!(" {hint}")
        };
        parts.push(Span::styled(
            hint,
            base.patch(color_role(settings, "dim_alt")),
        ));
    } else {
        let (tail, suffix) = text_around_cursor(query, cursor, text_room, &tail);
        let primary = base.patch(color_role(settings, "fg_primary"));
        parts.push(Span::styled(tail, primary));
        parts.push(Span::styled(
            caret,
            base.patch(color_role(settings, "accent")),
        ));
        parts.push(Span::styled(suffix, primary));
    }
    let used = parts.iter().map(Span::width).sum::<usize>();
    parts.push(Span::styled(
        " ".repeat(width.saturating_sub(1 + used)),
        base,
    ));
    Line::from(parts)
}

/// Shared catalog frame: framed width follows data, height follows the terminal.
pub(crate) fn catalog_frame(
    title: &str,
    position: &str,
    mut rows: Vec<Line<'static>>,
    width: usize,
    height: usize,
    settings: &dyn SettingsPort,
) -> Vec<Line<'static>> {
    frame_lines(
        Some(title),
        position,
        &mut rows,
        width,
        Some(height),
        settings,
    )
}
pub(crate) fn frame_lines(
    title: Option<&str>,
    position: &str,
    rows: &mut Vec<Line<'static>>,
    width: usize,
    height: Option<usize>,
    settings: &dyn SettingsPort,
) -> Vec<Line<'static>> {
    let width = width.max(4);
    let inner = width - 4;
    let muted = color_role(settings, "muted");
    let heading = title
        .map(|t| clip_visible(&format!(" {t} "), width - 4, "…"))
        .unwrap_or_default();
    let mut lines = vec![Line::styled(
        if title.is_some() {
            format!(
                "╭─{heading}{}╮",
                "─".repeat(width - 3 - visible_width(&heading))
            )
        } else {
            format!("╭{}╮", "─".repeat(width - 2))
        },
        muted,
    )];
    if let Some(height) = height {
        rows.resize_with(height.saturating_sub(2), Line::default);
    }
    for line in rows.drain(..) {
        let mut room = inner;
        let mut spans = vec![Span::styled("│", muted), Span::raw(" ")];
        for span in line.spans {
            let text = clip_visible(&span.content, room, "");
            room = room.saturating_sub(visible_width(&text));
            spans.push(Span::styled(text, line.style.patch(span.style)));
            if room == 0 {
                break;
            }
        }
        spans.push(Span::raw(" ".repeat(room + 1)));
        spans.push(Span::styled("│", muted));
        lines.push(Line::from(spans));
    }
    let position = clip_visible(position, width - 2, "");
    lines.push(Line::styled(
        format!(
            "╰{}{position}╯",
            "─".repeat(width - 2 - visible_width(&position))
        ),
        muted,
    ));
    lines
}

#[derive(Clone)]
pub struct ProviderColumns {
    pub headers: [String; 4],
    pub values: Arc<dyn Fn() -> Vec<[String; 4]> + Send + Sync>,
    pub active: Option<usize>,
}
#[derive(Clone, Default)]
pub struct CardDecoration {
    pub icon: String,
    pub icon_role: &'static str,
    pub label_role: &'static str,
    pub badge_role: &'static str,
}
#[derive(Clone, Default)]
pub struct CardDetails {
    pub center_selection: bool,
    pub status: String,
    pub status_role: &'static str,
    pub facts: Vec<String>,
    pub decorations: Vec<CardDecoration>,
}

pub struct ChoiceRequest {
    pub title: String,
    pub subtitle: String,
    pub items: Vec<MenuItem>,
    pub selected: usize,
    pub search: bool,
    pub response: oneshot::Sender<Option<usize>>,
}
pub struct MarkedChoiceRequest {
    pub title: String,
    pub subtitle: String,
    pub items: Vec<MenuItem>,
    pub selected: usize,
    pub checkable: usize,
    pub checked: BTreeSet<usize>,
    pub response: oneshot::Sender<(Option<usize>, BTreeSet<usize>)>,
}

pub struct ChoiceOverlay {
    title: String,
    subtitle: String,
    items: Vec<MenuItem>,
    indexes: Vec<usize>,
    cursor: usize,
    search: bool,
    compact: bool,
    simple_select: bool,
    provider: Option<ProviderColumns>,
    details: Option<CardDetails>,
    compact_facts_style: Option<&'static str>,
    list_wrap_facts: Option<bool>,
    expand_list: bool,
    footer: String,
    marked_footer: Option<String>,
    status_preview: Option<String>,
    show_search: bool,
    model_search_focus: Option<bool>,
    retained_suffix: usize,
    passive_preview: bool,
    extra_search: Vec<String>,
    folded_fields: Vec<String>,
    reset_search: bool,
    query: String,
    viewport: std::cell::Cell<usize>,
    render_revision: u64,
    marked_response: Option<oneshot::Sender<(Option<usize>, BTreeSet<usize>)>>,
    checkable: usize,
    checked: BTreeSet<usize>,
    response: Option<oneshot::Sender<Option<usize>>>,
}

impl ChoiceOverlay {
    pub fn new(request: ChoiceRequest) -> Self {
        let indexes: Vec<_> = (0..request.items.len()).collect();
        let mut overlay = Self {
            title: request.title,
            subtitle: request.subtitle,
            cursor: request.selected.min(indexes.len().saturating_sub(1)),
            items: request.items,
            indexes,
            search: request.search,
            compact: false,
            simple_select: false,
            provider: None,
            details: None,
            compact_facts_style: None,
            list_wrap_facts: None,
            expand_list: false,
            footer: String::new(),
            marked_footer: None,
            status_preview: None,
            show_search: request.search,
            model_search_focus: None,
            retained_suffix: 0,
            passive_preview: false,
            extra_search: vec![],
            folded_fields: vec![],
            reset_search: false,
            query: String::new(),
            viewport: std::cell::Cell::new(0),
            render_revision: 0,
            response: Some(request.response),
            marked_response: None,
            checkable: 0,
            checked: BTreeSet::new(),
        };
        overlay.adjust_cursor(1);
        overlay
    }
    pub fn with_marks(request: MarkedChoiceRequest) -> Self {
        let search = request.checkable == request.items.len();
        let indexes = (0..request.items.len()).collect::<Vec<_>>();
        let mut overlay = Self {
            title: request.title,
            subtitle: request.subtitle,
            cursor: request.selected.min(indexes.len().saturating_sub(1)),
            items: request.items,
            indexes,
            search,
            compact: false,
            simple_select: false,
            provider: None,
            details: None,
            compact_facts_style: None,
            list_wrap_facts: None,
            expand_list: false,
            footer: String::new(),
            marked_footer: None,
            status_preview: None,
            show_search: search,
            model_search_focus: None,
            retained_suffix: 0,
            passive_preview: false,
            extra_search: vec![],
            folded_fields: vec![],
            reset_search: false,
            query: String::new(),
            viewport: std::cell::Cell::new(0),
            render_revision: 0,
            response: None,
            marked_response: Some(request.response),
            checkable: request.checkable,
            checked: request.checked,
        };
        overlay.adjust_cursor(1);
        overlay
    }
    pub fn new_compact(request: ChoiceRequest) -> Self {
        let force_search = request.search;
        let mut menu = Self::new(request);
        menu.use_compact_frame(force_search);
        menu
    }

    pub(crate) fn passive_preview(mut self) -> Self {
        self.passive_preview = true;
        self
    }

    pub(crate) fn direct_select_footer(settings: &dyn SettingsPort) -> String {
        [
            "menu.card_select",
            "menu.card_confirm",
            "menu.hint_page",
            "menu.hint_edges",
            "menu.card_cancel",
        ]
        .map(|key| localize(settings, key))
        .join(&symbol(settings, "symbols.separator", " · "))
    }

    fn simple_choice(request: ChoiceRequest, footer: String) -> Self {
        let mut menu = Self::new(request);
        menu.simple_select = true;
        menu.footer = footer;
        menu
    }

    pub(crate) fn direct_select(request: ChoiceRequest, settings: &dyn SettingsPort) -> Self {
        Self::simple_choice(request, Self::direct_select_footer(settings))
    }

    pub(crate) fn danger_select(request: ChoiceRequest, footer: String) -> Self {
        // A danger request always selects the safe answer. The underlying
        // command may use either order; indexes map the two display rows
        // back to the original response contract, including number keys.
        let safe = request.selected;
        let mut menu = Self::simple_choice(request, footer);
        debug_assert_eq!(menu.indexes.len(), 2);
        if safe == 0 {
            menu.indexes.reverse();
        }
        menu.cursor = 1;
        menu.details = Some(CardDetails {
            decorations: [0, 1]
                .map(|index| CardDecoration {
                    label_role: if index == safe { "success" } else { "error" },
                    ..Default::default()
                })
                .into(),
            ..Default::default()
        });
        menu
    }

    pub fn with_status_preview(request: ChoiceRequest, status: String) -> Self {
        let mut menu = Self::new_compact(request);
        menu.status_preview = Some(status);
        menu
    }

    pub fn with_compact_marks(request: MarkedChoiceRequest) -> Self {
        let mut menu = Self::with_marks(request);
        menu.model_search_focus = menu.search.then_some(false);
        menu.use_compact_frame(menu.search);
        menu
    }
    pub(crate) fn with_detailed_marks(
        mut request: MarkedChoiceRequest,
        details: CardDetails,
    ) -> Self {
        let footer = std::mem::take(&mut request.subtitle);
        // Integration lists originally stored the leading toggle icon as a
        // badge in their non-terminal fallback. Actual badges are independent.
        for (item, decoration) in request.items.iter_mut().zip(&details.decorations) {
            if item.value == decoration.icon {
                item.value.clear();
            }
        }
        let mut menu = Self::with_marks(request);
        menu.use_compact_frame(menu.search);
        menu.details = Some(details);
        if !footer.is_empty() {
            menu.marked_footer = Some(footer.clone());
            menu.footer = footer;
        }
        menu
    }

    fn use_compact_frame(&mut self, force_search: bool) {
        self.compact = true;
        self.show_search = force_search
            || self
                .items
                .iter()
                .filter(|item| !item.is_separator())
                .count()
                >= 10;
        self.search = true;
        self.cache_footer();
    }

    pub fn provider_catalog(request: ChoiceRequest, presentation: ProviderColumns) -> Self {
        let mut overlay = Self::new(request);
        overlay.provider = Some(presentation);
        overlay.cache_footer();
        overlay
    }
    pub fn detailed_card(request: ChoiceRequest, details: CardDetails) -> Self {
        let mut overlay = Self::new_compact(request);
        overlay.details = Some(details);
        overlay
    }
    pub(crate) fn with_facts_style(mut self, style: &'static str) -> Self {
        self.compact_facts_style = Some(style);
        self
    }
    pub(crate) fn settings_form(mut request: ChoiceRequest, details: CardDetails) -> Self {
        request.search = false;
        let mut overlay = Self::detailed_card(request, details);
        // Settings forms are not searchable cards. Display translated
        // bindings separated by spaces, not the card separator.
        overlay.search = false;
        overlay.show_search = false;
        let settings = super::configuration::legacy_read::current_ui_settings();
        overlay.footer = ["menu.card_select", "menu.card_confirm", "menu.card_cancel"]
            .map(|key| localize(settings.as_ref(), key))
            .join("  ");
        overlay
    }

    pub(crate) fn set_card_details(&mut self, details: CardDetails) {
        self.details = Some(details);
    }
    pub(crate) fn list_card(
        request: ChoiceRequest,
        details: CardDetails,
        wrap_facts: bool,
    ) -> Self {
        let mut overlay = Self::detailed_card(request, details);
        overlay.list_wrap_facts = Some(wrap_facts);
        overlay
    }
    pub(crate) fn expanded_list_card(request: ChoiceRequest, details: CardDetails) -> Self {
        let mut overlay = Self::list_card(request, details, false);
        overlay.expand_list = true;
        overlay
    }
    /// Full-screen CardMenu with independent icon, name, hint and badge columns.
    pub(crate) fn render_card_catalog(
        &self,
        width: u16,
        preferred: usize,
        details: &CardDetails,
    ) -> Text<'static> {
        self.render_catalog_columns(width, preferred, details, &[])
    }

    pub(crate) fn render_catalog_columns(
        &self,
        width: u16,
        preferred: usize,
        details: &CardDetails,
        columns: &[String],
    ) -> Text<'static> {
        let owner = super::configuration::legacy_read::current_ui_settings();
        let width = usize::from(width).min(preferred).max(4);
        let height = self.viewport.get().saturating_sub(3).max(3);
        let list = super::super::commands::menus::_style::CardList {
            title: &self.title,
            items: &self.items,
            indices: &self.indexes,
            cursor: self.cursor,
            query: &self.query,
            show_search: true,
            details,
            wrap_facts: false,
            catalog: true,
            columns,
        };
        let rows = list.render(width - 4, height.saturating_sub(2), owner.as_ref());
        Text::from(catalog_frame(
            &self.title,
            "",
            rows.lines,
            width,
            height,
            owner.as_ref(),
        ))
    }

    pub(crate) fn extend_catalog_search(&mut self, extra: Vec<String>) {
        self.extra_search = extra;
        self.folded_fields.clear();
    }

    pub(crate) fn has_filter(&self) -> bool {
        !self.query.is_empty()
    }

    pub(crate) fn refresh_card_rows(&mut self, items: Vec<MenuItem>) -> bool {
        if items.len() != self.items.len()
            || items
                .iter()
                .zip(&self.items)
                .any(|(new, old)| new.label != old.label)
        {
            return false;
        }
        // The source replaces this row in the existing filtered list. The
        // next edit to the query applies the new text to the filter.
        self.items = items;
        self.folded_fields.clear();
        self.render_revision = self.render_revision.wrapping_add(1);
        true
    }

    fn cache_footer(&mut self) {
        if let Some(footer) = &self.marked_footer {
            self.footer.clone_from(footer);
            return;
        }
        let settings = super::configuration::legacy_read::current_ui_settings();
        let loc = |k| localize(settings.as_ref(), k);
        let mut parts = Vec::new();
        if let Some(focused) = self.model_search_focus {
            parts.push(loc(if focused {
                "menu.card_tab_models"
            } else {
                "menu.card_tab_search"
            }));
        } else if self.show_search || !self.query.is_empty() || self.provider.is_some() {
            parts.push(loc("menu.card_search"));
        }
        parts.push(loc("menu.card_select"));
        if self.marked_response.is_some() && self.model_search_focus != Some(true) {
            parts.push(loc("menu.card_toggle"));
        }
        parts.extend([loc("menu.card_confirm"), loc("menu.card_cancel")]);
        self.footer = format!(
            "  {}",
            parts.join(&symbol(settings.as_ref(), "symbols.separator", " · "))
        );
    }

    fn compact_frame(&self, width: usize) -> Text<'static> {
        use super::text_layout::rich_line_ranges;
        let owner = super::configuration::legacy_read::current_ui_settings();
        let settings = owner.as_ref();
        if width < 4 {
            return Text::from(Line::raw(clip_visible(&self.title, width, "")));
        }
        let empty = CardDetails::default();
        let details = self.details.as_ref().unwrap_or(&empty);
        let icons = details
            .decorations
            .iter()
            .map(|d| visible_width(&d.icon))
            .max()
            .unwrap_or(0);
        let icon_pad = if icons == 0 { 0 } else { icons + 1 };
        let detailed_marks = self.details.is_some() && self.marked_response.is_some();
        let model_marks = self.model_search_focus.map(|_| {
            (
                symbol(settings, "menu_icons.disabled", ""),
                symbol(settings, "menu_icons.enabled", ""),
            )
        });
        let mark_padding = if let Some((off, on)) = &model_marks {
            visible_width(off).max(visible_width(on))
        } else if detailed_marks {
            visible_width(&symbol(settings, "menu_icons.allow", "✓")) + 2
        } else {
            0
        };
        let desired = self
            .items
            .iter()
            .filter(|item| !item.is_separator())
            .map(|item| visible_width(&item.label) + visible_width(&item.value) + 5)
            .chain(std::iter::once(
                visible_width(&self.title) + visible_width(&details.status) + 4,
            ))
            .chain(details.facts.iter().map(|s| visible_width(s)))
            .chain(self.subtitle.split('\n').map(visible_width))
            .max()
            .unwrap_or(4)
            + icon_pad
            + mark_padding
            + 4;
        let width = width.min(desired).max(4);
        let content = width.saturating_sub(4).max(1);
        let wrap = |text: &str, width| {
            text.split('\n')
                .flat_map(|line| {
                    rich_line_ranges(line, width)
                        .into_iter()
                        .map(move |r| line[r].to_owned())
                })
                .collect::<Vec<_>>()
        };
        let mut rows = Vec::new();
        let facts_style = self.compact_facts_style.map(|name| {
            let setting = settings.get(&format!("styles.{name}"), serde_json::Value::Null);
            super::configuration::themes::terminal_style(setting.as_str().unwrap_or_default())
        });
        for (text, role, style) in [
            (self.title.as_str(), "accent", None),
            (details.status.as_str(), details.status_role, None),
            (self.subtitle.as_str(), "muted", None),
        ]
        .into_iter()
        .chain(
            details
                .facts
                .iter()
                .map(|s| (s.as_str(), "muted", facts_style)),
        ) {
            if text.is_empty() {
                continue;
            }
            for line in wrap(text, content) {
                let paint = style.unwrap_or_else(|| color_role(settings, role));
                rows.push(Line::styled(
                    line,
                    if role == "accent" {
                        paint.bold()
                    } else {
                        paint
                    },
                ));
            }
        }
        rows.push(Line::default());
        if self.show_search || !self.query.is_empty() {
            let placeholder = if self.model_search_focus == Some(false) {
                "menu.card_tab_search"
            } else {
                "menu.card_search"
            };
            rows.push(search_surface(
                &self.query,
                self.query.chars().count(),
                &localize(settings, placeholder),
                content,
                settings,
            ));
            rows.push(Line::default());
        }
        let header = rows.len();
        let mut selected = header..header;
        for (pos, &index) in self.indexes.iter().enumerate() {
            if detailed_marks && index == self.checkable {
                rows.push(menu_group_divider(content, settings));
            }
            let item = &self.items[index];
            if item.is_separator() {
                rows.push(menu_item_divider(
                    item,
                    pos,
                    self.indexes.len(),
                    content,
                    settings,
                ));
                continue;
            }
            let start = rows.len();
            let current = pos == self.cursor;
            let fall = CardDecoration::default();
            let dec = details.decorations.get(index).unwrap_or(&fall);
            let mut right = item.value.clone();
            if let Some((off, on)) = &model_marks {
                right.clone_from(if self.checked.contains(&index) {
                    on
                } else {
                    off
                });
            } else if self.checked.contains(&index) {
                let mark = symbol(settings, "menu_icons.allow", "✓");
                if detailed_marks {
                    right = mark;
                } else {
                    right.push_str(&format!("  {mark}"));
                }
            }
            let needed = visible_width(&right);
            let label_width = content.saturating_sub(5 + needed + icon_pad);
            if visible_width(&item.label) + icon_pad + needed + 5 <= content {
                let mut cells = Vec::new();
                if icon_pad > 0 {
                    cells.push(Span::styled(
                        format!("{} ", super::menu::cell(&dec.icon, icons, "left")),
                        color_role(settings, dec.icon_role),
                    ));
                }
                let status = if model_marks.is_some() && self.checked.contains(&index) {
                    "success"
                } else if dec.badge_role.is_empty() {
                    "dim_text"
                } else {
                    dec.badge_role
                };
                cells.push(Span::styled(
                    super::menu::cell(&item.label, label_width, "left"),
                    // The original pre-colors the icon, then emits a reset.
                    // On an unfocused row that reset drops the label role;
                    // on the focused row it restores the selection style.
                    if !current && icon_pad > 0 && !dec.icon_role.is_empty() {
                        ratatui::style::Style::default()
                    } else {
                        color_role(settings, dec.label_role)
                    },
                ));
                if !right.is_empty() {
                    cells.push(Span::styled(
                        format!("  {right}"),
                        color_role(settings, status),
                    ));
                }
                rows.push(menu_row(cells, content, current, 0, settings));
            } else {
                let label = if icon_pad == 0 {
                    item.label.clone()
                } else {
                    format!(
                        "{} {}",
                        super::menu::cell(&dec.icon, icons, "left"),
                        item.label
                    )
                };
                for line in wrap(
                    format!("{label}  {right}").trim_end(),
                    content.saturating_sub(3).max(1),
                ) {
                    rows.push(menu_row(
                        vec![Span::styled(line, color_role(settings, dec.label_role))],
                        content,
                        current,
                        0,
                        settings,
                    ));
                }
            }
            if current {
                selected = start..rows.len();
            }
        }
        if self.indexes.is_empty() {
            rows.extend(
                wrap(&localize(settings, "common.no_data"), content)
                    .into_iter()
                    .map(Line::raw),
            );
        }
        if !self.search {
            // SettingsMenu supplies the full panel. The shell, not the
            // card, adds the localized overflow notice on short terminals.
            return Text::from(frame_lines(None, "", &mut rows, width, None, settings));
        }
        let height = match self.viewport.get() {
            0 => 10,
            n => n.saturating_sub(2).max(1),
        };
        let pinned = if (details.center_selection || model_marks.is_some())
            && header + selected.len() <= height
        {
            header
        } else {
            0
        };
        let start = if details.center_selection {
            let body = height - pinned;
            (selected.start - pinned + selected.len() / 2)
                .saturating_sub(body / 2)
                .min(rows.len().saturating_sub(height))
        } else {
            selected.end.saturating_sub(height).min(selected.start)
        };
        rows.drain(pinned..pinned + start);
        rows.truncate(height);
        Text::from(frame_lines(None, "", &mut rows, width, None, settings))
    }

    fn provider_frame(&self, width: usize, provider: &ProviderColumns) -> Text<'static> {
        use super::menu::cell;
        let owner = super::configuration::legacy_read::current_ui_settings();
        let settings = owner.as_ref();
        let values = (provider.values)();
        let full_widths = std::array::from_fn::<_, 4, _>(|i| {
            provider
                .headers
                .get(i)
                .map(|header| {
                    values
                        .iter()
                        .map(|v| visible_width(&v[i]))
                        .max()
                        .unwrap_or(0)
                        .max(visible_width(header))
                })
                .unwrap_or(0)
        });
        let label_size = self
            .items
            .iter()
            .map(|i| visible_width(&i.label))
            .max()
            .unwrap_or(1);
        let desired = (label_size + full_widths.iter().map(|w| w + 2).sum::<usize>() + 20)
            .max(visible_width(&self.title) + 8)
            .max(32);
        let width = width.min(desired).max(8);
        let inner = width - 4;
        let height = self.viewport.get().saturating_sub(3).max(6);
        let mut lines = vec![
            search_surface(
                &self.query,
                self.query.chars().count(),
                &localize(settings, "menu.card_search"),
                inner,
                settings,
            ),
            Line::default(),
        ];
        let muted = color_role(settings, "dim_text");
        let accent = color_role(settings, "accent");
        // The frame is sized by the whole catalog; column layout follows
        // only filtered rows. Clip the final row, not whole columns.
        let widths = std::array::from_fn::<_, 4, _>(|col| {
            self.indexes
                .iter()
                .filter_map(|&i| values.get(i))
                .map(|row| visible_width(&row[col]))
                .max()
                .unwrap_or_default()
                .max(visible_width(&provider.headers[col]))
        });
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2) as usize;
        let icons = self.indexes.iter().any(|&i| i == values.len() + 1);
        let icon = if icons {
            symbol(settings, "menu_icons.add", "+")
        } else {
            String::new()
        };
        let free = super::menu::row_avail(inner, &icon, settings);
        let label_size = self
            .indexes
            .iter()
            .map(|&i| visible_width(&self.items[i].label))
            .max()
            .unwrap_or(1);
        let active = usize::from(provider.active.is_some_and(|id| self.indexes.contains(&id))) * 3;
        let fixed = widths
            .iter()
            .filter(|&&w| w > 0)
            .map(|w| w + 2)
            .sum::<usize>()
            + active;
        let hint_width = free.saturating_sub(fixed + label_size.min((free / 2).max(24)) + 2);
        let hint_space = if hint_width >= 8 { hint_width + 2 } else { 0 };
        let label_width = label_size
            .max(1)
            .min(free.saturating_sub(fixed + hint_space).max(8));
        let meta = |columns: &[String; 4]| -> Vec<Span<'static>> {
            columns
                .iter()
                .enumerate()
                .filter(|(i, _)| widths[*i] > 0)
                .map(|(i, text)| {
                    Span::styled(format!("  {}", cell(text, widths[i], "right")), muted)
                })
                .collect()
        };
        if self.indexes.is_empty() {
            lines.push(Line::styled(
                format!("  {}", localize(settings, "common.no_data")),
                muted,
            ));
        } else {
            let mut header = vec![Span::raw(" ".repeat(label_width + hint_space))];
            header.extend(meta(&provider.headers));
            lines.push(menu_row(header, inner, false, indent, settings));
        }
        let (start, end, above, below) = scroll_window(
            self.indexes.len(),
            self.cursor,
            height.saturating_sub(5).max(1),
        );
        if above > 0 {
            lines.push(super::super::commands::menus::_style::more_note(
                above, true, settings,
            ));
        }
        for pos in start..end {
            let index = self.indexes[pos];
            let item = &self.items[index];
            if item.is_separator() {
                lines.push(menu_item_divider(
                    item,
                    pos,
                    self.indexes.len(),
                    inner,
                    settings,
                ));
                continue;
            }
            let mut spans = Vec::new();
            if let Some(data) = values.get(index) {
                if icons {
                    spans.push(Span::raw("  "));
                }
                spans.push(Span::raw(cell(
                    &item.label,
                    label_width + hint_space,
                    "left",
                )));
                spans.extend(meta(data));
                if provider.active == Some(index) {
                    spans.push(Span::styled(
                        format!("  {}", symbol(settings, "menu_icons.back", "◄")),
                        color_role(settings, "success"),
                    ));
                }
            } else {
                if index == values.len() + 1 {
                    spans.push(Span::styled(
                        format!("{} ", symbol(settings, "menu_icons.add", "+")),
                        accent,
                    ));
                }
                spans.push(Span::styled(
                    cell(&item.label, label_width, "left"),
                    accent.bold(),
                ));
                // Action items still have the empty metadata cells in the
                // shared catalog grid, including its right-edge ellipsis.
                if hint_space > 0 {
                    spans.push(Span::styled(" ".repeat(hint_space), muted));
                }
                spans.extend(meta(&Default::default()));
            }
            lines.push(menu_row(spans, inner, pos == self.cursor, indent, settings));
        }
        if below > 0 {
            lines.push(super::super::commands::menus::_style::more_note(
                below, false, settings,
            ));
        }
        Text::from(catalog_frame(
            &self.title,
            "",
            lines,
            width,
            height,
            settings,
        ))
    }

    fn finish(&mut self, choice: Option<usize>) {
        if let Some(response) = self.response.take() {
            let _ = response.send(choice);
        }
        if let Some(response) = self.marked_response.take() {
            let _ = response.send((choice, self.checked.clone()));
        }
    }
    pub(crate) fn retain_suffix(&mut self, count: usize) {
        self.retained_suffix = count.min(self.items.len());
    }
    pub(crate) fn displayed_indices(&self) -> &[usize] {
        &self.indexes
    }
    pub(crate) fn selected(&self) -> Option<usize> {
        self.indexes
            .get(self.cursor)
            .copied()
            .filter(|&i| !self.items[i].is_separator())
    }
    fn adjust_cursor(&mut self, delta: isize) {
        let n = self.indexes.len();
        for _ in 0..n {
            if self.selected().is_some() {
                return;
            }
            self.cursor = (self.cursor as isize + delta).rem_euclid(n as isize) as usize;
        }
    }
    fn move_cursor(&mut self, delta: isize) {
        if !self.indexes.is_empty() {
            self.cursor =
                (self.cursor as isize + delta).rem_euclid(self.indexes.len() as isize) as usize;
            self.adjust_cursor(delta);
        }
    }
    fn page_cursor(&mut self, delta: isize) {
        let last = self.indexes.len().saturating_sub(1);
        let mut target = self.cursor.saturating_add_signed(delta).min(last);
        if target != self.cursor
            && self
                .indexes
                .get(target)
                .is_some_and(|&index| !self.items[index].is_separator())
        {
            self.cursor = target;
            return;
        }
        // A page is bounded, unlike a single arrow step. Do not wrap to
        // another setting if the end of the page is a divider.
        while let Some(next) = target
            .checked_add_signed(delta.signum())
            .filter(|&n| n <= last)
        {
            target = next;
            if self
                .indexes
                .get(next)
                .is_some_and(|&index| !self.items[index].is_separator())
            {
                self.cursor = next;
                break;
            }
        }
    }
}

impl Overlay for ChoiceOverlay {
    fn is_passive_preview(&self) -> bool {
        self.passive_preview
    }
    fn inline_text(&self) -> bool {
        self.compact || self.provider.is_some()
    }
    fn hint_follows_body(&self) -> bool {
        self.provider.is_some()
    }
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: self.model_search_focus.unwrap_or(self.search),
            expand_height: self.expand_list || self.search && !self.compact,
            restore_input_to_bottom: self.search && !self.compact,
            top_margin_rows: usize::from(
                !self.compact && !self.simple_select && self.provider.is_none(),
            ),
            show_status: self.status_preview.is_some(),
            status_text: self.status_preview.clone(),
            ..Default::default()
        }
    }
    fn hint(&self) -> &str {
        if self.simple_select {
            return &self.footer;
        }
        if !self.footer.is_empty() && (self.compact || self.provider.is_some()) {
            return if self.compact {
                self.footer.trim_start()
            } else {
                &self.footer
            };
        }
        if self.marked_response.is_some() {
            "↑↓ · Space · Enter · Esc"
        } else {
            "↑↓ · Enter · Esc"
        }
    }
    fn is_finished(&self) -> bool {
        self.response.is_none() && self.marked_response.is_none()
    }
    fn set_viewport(&self, rows: usize, _cursor: usize) {
        self.viewport.set(rows);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        use ratatui::{style::Style, text::Span};
        let width = width as usize;
        if let Some(provider) = &self.provider {
            return Renderable::Styled(self.provider_frame(width, provider));
        }
        if let (Some(wrap_facts), Some(details)) = (self.list_wrap_facts, self.details.as_ref()) {
            let owner = super::configuration::legacy_read::current_ui_settings();
            let list = super::super::commands::menus::_style::CardList {
                title: &self.title,
                items: &self.items,
                indices: &self.indexes,
                cursor: self.cursor,
                query: &self.query,
                show_search: self.show_search,
                details,
                wrap_facts,
                catalog: false,
                columns: &[],
            };
            return Renderable::Styled(list.render(width, self.viewport.get(), owner.as_ref()));
        }
        if self.compact {
            return Renderable::Styled(self.compact_frame(width));
        }
        if self.simple_select {
            let owner = super::configuration::legacy_read::current_ui_settings();
            let settings = owner.as_ref();
            let accent = color_role(settings, "accent").bold();
            let indent = settings
                .get("spacing.menu_indent", 2.into())
                .as_u64()
                .unwrap_or(2)
                .min(width as u64) as usize;
            let mut rows = vec![];
            if !self.title.is_empty() {
                rows.extend(self.title.lines().map(|line| {
                    Line::styled(
                        format!("  {}", clip_visible(line, width.saturating_sub(3), "…")),
                        accent,
                    )
                }));
                rows.push(Line::default());
            }
            let (start, end, above, below) = scroll_window(
                self.indexes.len(),
                self.cursor,
                self.viewport.get().saturating_sub(rows.len()).max(1),
            );
            if above > 0 {
                rows.push(super::super::commands::menus::_style::more_note(
                    above, true, settings,
                ));
            }
            for pos in start..end {
                let item = &self.items[self.indexes[pos]];
                rows.push(if item.is_separator() {
                    menu_item_divider(item, pos, self.indexes.len(), width, settings)
                } else {
                    let label_style = self
                        .details
                        .as_ref()
                        .and_then(|d| d.decorations.get(self.indexes[pos]))
                        .filter(|deco| !deco.label_role.is_empty())
                        .map(|deco| color_role(settings, deco.label_role))
                        .unwrap_or_default();
                    let mut cells = vec![Span::styled(item.label.clone(), label_style)];
                    if !item.value.is_empty() {
                        cells.push(Span::raw(format!("  {}", item.value)));
                    }
                    menu_row(cells, width, pos == self.cursor, indent, settings)
                });
            }
            if below > 0 {
                rows.push(super::super::commands::menus::_style::more_note(
                    below, false, settings,
                ));
            }
            return Renderable::Styled(Text::from(rows));
        }
        let mut lines = vec![Line::styled(
            clip_visible(&self.title, width, "…"),
            ratatui::style::Style::new().bold(),
        )];
        if !self.subtitle.is_empty() {
            lines.push(Line::from(clip_visible(&self.subtitle, width, "…")));
        }
        if self.search {
            lines.push(Line::from(clip_visible(
                &format!("⌕ {}", self.query),
                width,
                "…",
            )));
        }
        let viewport = self.viewport.get();
        let budget = if self.search && viewport > 0 {
            viewport.saturating_sub(lines.len() + 2).max(1)
        } else {
            10
        };
        if self.indexes.is_empty() && self.search {
            let settings = super::configuration::legacy_read::current_ui_settings();
            let message = crate::interfaces::shared::localization::Localization::new(&*settings)
                .t("common.no_data", &Default::default())
                .unwrap_or_else(|_| "No data".to_owned());
            lines.push(Line::styled(
                clip_visible(&message, width, "…"),
                ratatui::style::Style::new().dim(),
            ));
        }
        let (start, end, above, below) = scroll_window(self.indexes.len(), self.cursor, budget);
        if self.search && !self.title.is_empty() {
            let pickable = self
                .indexes
                .iter()
                .filter(|&&i| !self.items[i].is_separator())
                .count();
            if pickable >= 8 || above > 0 || below > 0 {
                let rank = self
                    .indexes
                    .iter()
                    .take(self.cursor + 1)
                    .filter(|&&i| !self.items[i].is_separator())
                    .count();
                let counter = format!("{rank}/{pickable}");
                let title_width = width.saturating_sub(counter.len() + 2);
                if title_width > 0 {
                    let title = clip_visible(&self.title, title_width, "…");
                    let padding = width
                        .saturating_sub(super::text_layout::visible_width(&title) + counter.len());
                    lines[0] = Line::from(vec![
                        Span::styled(title, Style::default().bold()),
                        Span::raw(" ".repeat(padding)),
                        Span::styled(counter, Style::default().dim()),
                    ]);
                }
            }
        }
        if above > 0 {
            lines.push(Line::from(format!("  ↑ {above}")));
        }
        for i in start..end {
            let item = &self.items[self.indexes[i]];
            if item.is_separator() {
                let owner = super::configuration::legacy_read::current_ui_settings();
                lines.push(menu_item_divider(
                    item,
                    i,
                    self.indexes.len(),
                    width,
                    owner.as_ref(),
                ));
                continue;
            }
            let marker = if i == self.cursor { "›" } else { " " };
            let mut row = format!("{marker} {}", item.label);
            if !item.value.is_empty() {
                row.push_str(&format!("  {}", item.value));
            }
            if !item.hint.is_empty() {
                row.push_str(&format!("  {}", item.hint));
            }
            if self.checked.contains(&self.indexes[i]) {
                row.push_str("  ✓");
            }
            let row = clip_visible(&row, width, "…");
            lines.push(if i == self.cursor {
                Line::styled(row, ratatui::style::Style::new().reversed())
            } else {
                Line::from(row)
            });
        }
        if below > 0 {
            lines.push(Line::from(format!("  ↓ {below}")));
        }
        if self.search && viewport > 0 {
            lines.resize_with(viewport.saturating_sub(2).max(1), Line::default);
        }
        Renderable::Styled(Text::from(lines))
    }
    fn take_reset_text(&mut self) -> bool {
        std::mem::take(&mut self.reset_search)
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if forced_cancel(key, event) {
            self.finish(None);
            return true;
        }
        let direct = event.and_then(|e| {
            if let Event::Key(k) = e {
                Some(k.code)
            } else {
                None
            }
        });
        match (key, direct) {
            ("tab", _) if self.model_search_focus.is_some() => {
                self.model_search_focus = self.model_search_focus.map(|focused| !focused);
                self.cache_footer();
            }
            ("space" | " ", _) if self.model_search_focus == Some(true) => return false,
            ("escape", _)
                if (self.compact || self.provider.is_some()) && !self.query.is_empty() =>
            {
                self.on_text_changed("");
                self.reset_search = true;
            }
            ("escape", _) => self.finish(None),
            ("enter", _) => {
                if let Some(choice) = self.selected() {
                    self.finish(Some(choice));
                } else if self.indexes.is_empty() && !self.compact {
                    self.finish(None);
                }
            }
            ("space" | " ", _) if self.marked_response.is_some() => {
                if let Some(&index) = self
                    .indexes
                    .get(self.cursor)
                    .filter(|&&i| i < self.checkable && !self.items[i].is_separator())
                {
                    if !self.checked.insert(index) {
                        self.checked.remove(&index);
                    }
                }
            }
            ("up", _) => self.move_cursor(-1),
            ("down", _) => self.move_cursor(1),
            (_, Some(KeyCode::PageUp)) | ("pageup" | "page-up", _) => self.page_cursor(-5),
            (_, Some(KeyCode::PageDown)) | ("pagedown" | "page-down", _) => self.page_cursor(5),
            ("k", _) if !self.search => self.move_cursor(-1),
            ("j", _) if !self.search => self.move_cursor(1),
            ("q" | "Q", _) if !self.search => self.finish(None),
            (_, Some(KeyCode::Char(digit))) if self.simple_select && digit.is_ascii_digit() => {
                let chosen = digit
                    .to_digit(10)
                    .and_then(|n| n.checked_sub(1))
                    .and_then(|n| self.indexes.get(n as usize))
                    .copied()
                    .filter(|&i| !self.items[i].is_separator());
                if let Some(index) = chosen {
                    self.finish(Some(index));
                }
            }
            ("home", _) if !self.search => {
                self.cursor = 0;
                self.adjust_cursor(1);
            }
            ("end", _) if !self.search => {
                self.cursor = self.indexes.len().saturating_sub(1);
                self.adjust_cursor(-1);
            }
            _ => return false,
        }
        true
    }
    fn replace_catalog(
        &mut self,
        title: &str,
        subtitle: String,
        items: Vec<MenuItem>,
        remap: Vec<Option<usize>>,
    ) -> bool {
        if self.title != title
            || self.items.len() != remap.len()
            || self.marked_response.is_some()
            || self.response.is_none()
        {
            return false;
        }
        let selected = self
            .indexes
            .get(self.cursor)
            .and_then(|&i| remap.get(i).copied().flatten());
        let query = std::mem::take(&mut self.query);
        self.items = items;
        self.folded_fields.clear();
        self.render_revision = self.render_revision.wrapping_add(1);
        self.subtitle = subtitle;
        self.indexes = (0..self.items.len()).collect();
        self.cursor = 0;
        self.on_text_changed(&query);
        if let Some(cursor) = selected.and_then(|id| self.indexes.iter().position(|&i| i == id)) {
            self.cursor = cursor;
        }
        self.adjust_cursor(1);
        true
    }
    fn replace_menu_items(&mut self, items: Vec<MenuItem>) -> bool {
        // Usage listeners only refresh a catalog with the same stable row names.
        // A queued refresh must not overwrite a different, newer menu.
        if self.items.len() != items.len()
            || self
                .items
                .iter()
                .zip(&items)
                .any(|(a, b)| a.label != b.label)
        {
            return false;
        }
        let selected = self.indexes.get(self.cursor).copied();
        let query = self.query.clone();
        self.items = items;
        self.folded_fields.clear();
        self.render_revision = self.render_revision.wrapping_add(1);
        if self.search && !query.is_empty() {
            self.query.clear();
            self.on_text_changed(&query);
            if let Some(index) =
                selected.and_then(|id| self.indexes.iter().position(|&current| current == id))
            {
                self.cursor = index;
            }
        }
        true
    }
    fn version(&self) -> Option<serde_json::Value> {
        Some(serde_json::json!([
            self.render_revision,
            self.cursor,
            self.viewport.get(),
            self.query,
            self.checked,
            self.model_search_focus,
        ]))
    }
    fn on_text_changed(&mut self, text: &str) {
        if !self.search || text == self.query {
            return;
        }
        let footer_changed =
            self.compact && !self.show_search && text.is_empty() != self.query.is_empty();
        self.query = text.into();
        if footer_changed {
            self.cache_footer();
        }
        use unicode_casefold::UnicodeCaseFold;
        let needle = if self.compact {
            text.trim().case_fold().collect::<String>()
        } else {
            text.trim().to_lowercase()
        };
        // CardMenu searches immutable label/hint/badge fields. Build the
        // Unicode-folded index only when someone actually types, then reuse
        // it across keystrokes, clearing it when rows or extra fields change.
        if self.compact && !needle.is_empty() && self.folded_fields.is_empty() {
            self.folded_fields
                .extend(self.items.iter().enumerate().map(|(i, row)| {
                    let extra = self
                        .extra_search
                        .get(i)
                        .map(String::as_str)
                        .unwrap_or_default();
                    format!("{} {} {} {extra}", row.label, row.hint, row.value)
                        .case_fold()
                        .collect::<String>()
                }));
        }
        let tokens: Vec<_> = needle.split_whitespace().collect();
        let suffix_start = self.items.len().saturating_sub(self.retained_suffix);
        self.indexes.clear();
        for (index, row) in self.items.iter().enumerate() {
            let include = if needle.is_empty() || index >= suffix_start {
                true
            } else if row.is_separator() {
                false
            } else if self.compact {
                tokens
                    .iter()
                    .all(|token| self.folded_fields[index].contains(*token))
            } else {
                [&row.label, &row.value, &row.hint]
                    .iter()
                    .any(|field| field.to_lowercase().contains(&needle))
            };
            if include {
                self.indexes.push(index);
            }
        }
        self.cursor = 0;
        self.adjust_cursor(1);
    }
}

pub struct TextRequest {
    pub label: String,
    pub initial: String,
    pub password: bool,
    pub validator: Option<TextValidator>,
    pub response: oneshot::Sender<Option<String>>,
}
pub struct TextOverlay {
    request: Option<TextRequest>,
    settings: Arc<dyn SettingsPort>,
    cursor: std::cell::Cell<usize>,
    text: String,
    error: Option<String>,
    footer: String,
}
impl TextOverlay {
    pub fn new(request: TextRequest) -> Self {
        Self::with_settings(
            request,
            super::configuration::legacy_read::current_ui_settings(),
        )
    }
    pub(crate) fn with_settings(request: TextRequest, settings: Arc<dyn SettingsPort>) -> Self {
        let owner = settings.as_ref();
        let footer = format!(
            "  {}{}{}",
            localize(owner, "menu.card_confirm"),
            symbol(owner, "symbols.separator", " · "),
            localize(owner, "menu.card_cancel")
        );
        Self {
            request: Some(request),
            settings,
            cursor: std::cell::Cell::new(0),
            text: String::new(),
            error: None,
            footer,
        }
    }
}
impl Overlay for TextOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: true,
            password: self
                .request
                .as_ref()
                .is_some_and(|request| request.password),
            ..OverlayProperties::default()
        }
    }
    fn inline_text(&self) -> bool {
        true
    }
    fn hint_follows_body(&self) -> bool {
        true
    }
    fn is_finished(&self) -> bool {
        self.request.is_none()
    }
    fn hint(&self) -> &str {
        &self.footer
    }
    fn version(&self) -> Option<serde_json::Value> {
        if self
            .request
            .as_ref()
            .is_some_and(|request| request.password)
        {
            return None;
        }
        Some(serde_json::json!([
            self.text,
            self.cursor.get(),
            self.error
        ]))
    }
    fn set_viewport(&self, _: usize, cursor: usize) {
        self.cursor.set(cursor);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let Some(request) = &self.request else {
            return Renderable::Styled(Text::default());
        };
        let settings = self.settings.as_ref();
        let width = usize::from(width);
        let mut lines = Vec::new();
        if !request.label.is_empty() {
            for title in request.label.split('\n') {
                let shown = clip_visible(title, width.saturating_sub(3), "…");
                lines.push(Line::styled(
                    format!("  {shown}"),
                    color_role(settings, "accent").bold(),
                ));
            }
        }
        let shown = if request.password {
            symbol(settings, "symbols.password", "•").repeat(self.text.chars().count())
        } else {
            self.text.clone()
        };
        let prompt = symbol(settings, "symbols.prompt", "❯");
        lines.push(input_surface(
            &shown,
            self.cursor.get(),
            "",
            width,
            &prompt,
            settings,
        ));
        if !request.password && !request.initial.is_empty() && self.text.is_empty() {
            let hint = crate::interfaces::shared::localization::Localization::new(settings)
                .t(
                    "menu.default_hint",
                    serde_json::json!({"value":request.initial})
                        .as_object()
                        .unwrap(),
                )
                .unwrap_or_default();
            let indent = settings
                .get("spacing.menu_row_indent", 4.into())
                .as_u64()
                .unwrap_or(4)
                .min(width as u64) as usize;
            lines.push(Line::styled(
                clip_visible(&format!("{}{hint}", " ".repeat(indent)), width, ""),
                color_role(settings, "dim_text"),
            ));
        }
        if let Some(error) = &self.error {
            lines.push(Line::styled(
                // TextOverlay is a one-row control. Unlike a Rich paragraph,
                // the source clips its validation error at the terminal edge.
                clip_visible(
                    &format!("    {} {error}", symbol(settings, "symbols.error", "✗")),
                    width,
                    "",
                ),
                color_role(settings, "error"),
            ));
        }
        Renderable::Styled(Text::from(lines))
    }
    fn on_text_changed(&mut self, text: &str) {
        if self.text != text {
            self.text = text.into();
            self.error = None;
        }
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        match key {
            "enter" => {
                let Some(request) = self.request.as_ref() else {
                    return true;
                };
                let text = self.text.trim();
                let text = if text.is_empty() {
                    &request.initial
                } else {
                    text
                };
                if let Some(error) = request.validator.as_ref().and_then(|check| check(text)) {
                    self.error = Some(error);
                } else {
                    let text = text.to_owned();
                    let _ = self.request.take().unwrap().response.send(Some(text));
                }
                true
            }
            "escape" | "c-c" => {
                if let Some(request) = self.request.take() {
                    let _ = request.response.send(None);
                }
                true
            }
            _ => false,
        }
    }
}

/// Terminal shells may route Ctrl-C through the semantic Escape handler;
/// preserve the bypass of custom callbacks from the original panel contract.
fn forced_cancel(key: &str, event: Option<&Event>) -> bool {
    key == "c-c"
        || matches!(
            event,
            Some(Event::Key(key))
                if key.modifiers.contains(KeyModifiers::CONTROL)
                    && matches!(key.code, KeyCode::Char('c' | 'C'))
        )
}

type PanelRender = Box<dyn Fn(usize, u16) -> Text<'static> + Send + Sync>;
type PanelKey = Box<dyn FnMut(&str, usize) -> Option<(bool, usize, usize)> + Send>;
type PanelNavigation = Box<dyn FnMut() + Send>;

/// Adapt a caller-rendered page to the native modal state machine without
/// prescribing a catalog, a Ratatui widget, or its choice payload.
pub struct PanelOverlay {
    draw: PanelRender,
    on_key: Option<PanelKey>,
    on_navigation: Option<PanelNavigation>,
    hint: String,
    total: usize,
    pub selected: usize,
    text: String,
    wants_text: bool,
    allow_back: bool,
    allow_forward: bool,
    revision: u64,
    response: Option<oneshot::Sender<Option<isize>>>,
}

impl PanelOverlay {
    pub fn new(
        total: usize,
        hint: impl Into<String>,
        draw: impl Fn(usize, u16) -> Text<'static> + Send + Sync + 'static,
        response: oneshot::Sender<Option<isize>>,
    ) -> Self {
        Self {
            draw: Box::new(draw),
            on_key: None,
            on_navigation: None,
            hint: hint.into(),
            total,
            selected: 0,
            text: String::new(),
            wants_text: false,
            allow_back: false,
            allow_forward: false,
            revision: 0,
            response: Some(response),
        }
    }
    pub fn with_key(
        mut self,
        handle: impl FnMut(&str, usize) -> Option<(bool, usize, usize)> + Send + 'static,
    ) -> Self {
        self.on_key = Some(Box::new(handle));
        self
    }
    pub fn with_navigation(mut self, navigate: impl FnMut() + Send + 'static) -> Self {
        self.on_navigation = Some(Box::new(navigate));
        self
    }
    pub fn with_text_input(mut self, enabled: bool) -> Self {
        self.wants_text = enabled;
        self
    }
    pub fn with_return_navigation(mut self, back: bool, forward: bool) -> Self {
        self.allow_back = back;
        self.allow_forward = forward;
        self
    }
    fn finish(&mut self, selection: Option<isize>) {
        if let Some(response) = self.response.take() {
            let _ = response.send(selection);
        }
    }
}

impl Overlay for PanelOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            wants_text: self.wants_text,
            ..Default::default()
        }
    }
    fn version(&self) -> Option<serde_json::Value> {
        Some(serde_json::json!([
            self.selected,
            self.total,
            self.text,
            self.revision
        ]))
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled((self.draw)(self.selected, width))
    }
    fn hint(&self) -> &str {
        &self.hint
    }
    fn is_finished(&self) -> bool {
        self.response.is_none()
    }
    fn handle_key(&mut self, key: &str, event: Option<&Event>) -> bool {
        if forced_cancel(key, event) {
            self.finish(None);
            return true;
        }
        if matches!(key, "up" | "down" | "home" | "end" | "pageup" | "pagedown") {
            if let Some(navigate) = self.on_navigation.as_mut() {
                navigate();
                self.revision = self.revision.wrapping_add(1);
            }
        }
        match key {
            "up" | "down" => {
                if self.total > 0 {
                    let step = if key == "up" { self.total - 1 } else { 1 };
                    self.selected = (self.selected + step) % self.total;
                }
            }
            "home" if self.total > 0 => self.selected = 0,
            "end" if self.total > 0 => self.selected = self.total - 1,
            "pageup" if self.total > 0 => self.selected = self.selected.saturating_sub(5),
            "pagedown" if self.total > 0 => self.selected = (self.selected + 5).min(self.total - 1),
            "enter" => {
                if self.total > 0 {
                    self.finish(Some(self.selected as isize));
                }
            }
            "left" if self.allow_back => self.finish(Some(-(self.selected as isize + 2))),
            "right" if self.allow_forward => self.finish(Some(self.selected as isize)),
            key if self.on_key.is_some() => {
                if let Some((handled, selected, total)) =
                    self.on_key.as_mut().unwrap()(key, self.selected)
                {
                    self.revision = self.revision.wrapping_add(1);
                    if handled {
                        self.selected = selected;
                        self.total = total;
                    } else {
                        self.finish(None);
                    }
                }
            }
            "escape" => self.finish(None),
            _ if self.wants_text => return false,
            _ => {}
        }
        true
    }
    fn on_text_changed(&mut self, text: &str) {
        self.text = text.into();
        self.selected = 0;
        self.revision = self.revision.wrapping_add(1);
    }
}

#[cfg(test)]
mod search_tests {
    use super::*;

    #[test]
    fn danger_menu_maps_display_order_without_changing_the_safe_default() {
        use crossterm::event::{KeyEvent, KeyModifiers};
        for safe in [0, 1] {
            for (key, expected) in [
                ("escape", None),
                ("enter", Some(safe)),
                ("2", Some(safe)),
                ("1", Some(1 - safe)),
                ("up", Some(1 - safe)),
            ] {
                let (response, mut received) = oneshot::channel();
                let mut menu = ChoiceOverlay::danger_select(
                    ChoiceRequest {
                        title: "Test".into(),
                        subtitle: String::new(),
                        items: [0, 1]
                            .map(|i| MenuItem::label(if i == safe { "No" } else { "Yes" }))
                            .into(),
                        selected: safe,
                        search: false,
                        response,
                    },
                    String::new(),
                );
                assert_eq!(menu.selected(), Some(safe));
                assert_eq!(menu.items[menu.indexes[0]].label, "Yes");
                assert_eq!(menu.items[menu.indexes[1]].label, "No");
                let key_event = match key {
                    "1" | "2" => Some(Event::Key(KeyEvent::new(
                        KeyCode::Char(key.chars().next().unwrap()),
                        KeyModifiers::NONE,
                    ))),
                    _ => None,
                };
                assert!(menu.handle_key(key, key_event.as_ref()));
                if key == "up" {
                    assert!(menu.handle_key("enter", None));
                }
                assert_eq!(received.try_recv().unwrap(), expected);
            }
        }
    }

    #[test]
    fn model_list_centers_selection_until_the_last_page() {
        let (response, _receive) = oneshot::channel();
        let mut menu = ChoiceOverlay::with_detailed_marks(
            MarkedChoiceRequest {
                title: "Models".into(),
                subtitle: String::new(),
                items: (0..20)
                    .map(|i| MenuItem::label(format!("model-{i:02}")))
                    .collect(),
                selected: 0,
                checkable: 20,
                checked: Default::default(),
                response,
            },
            CardDetails {
                center_selection: true,
                ..Default::default()
            },
        );
        menu.viewport.set(11);
        let visible = |menu: &ChoiceOverlay| {
            menu.compact_frame(80)
                .lines
                .iter()
                .filter_map(|line| {
                    let text = line.to_string();
                    let (_, id) = text.split_once("model-")?;
                    Some(id[..2].parse::<usize>().unwrap())
                })
                .collect::<Vec<_>>()
        };
        assert_eq!(visible(&menu), [0, 1, 2, 3, 4]);
        for _ in 0..10 {
            menu.handle_key("down", None);
        }
        assert_eq!(visible(&menu), [8, 9, 10, 11, 12]);
        menu.handle_key("up", None);
        assert_eq!(visible(&menu), [7, 8, 9, 10, 11]);
        menu.cursor = 19;
        assert_eq!(visible(&menu), [15, 16, 17, 18, 19]);
    }

    #[test]
    fn indicator_rows_follow_the_actual_window_position() {
        assert_eq!(scroll_window(12, 0, 5), (0, 4, 0, 8));
        assert_eq!(scroll_window(12, 6, 5), (5, 8, 5, 4));
        assert_eq!(scroll_window(12, 11, 5), (8, 12, 8, 0));
        assert_eq!(scroll_window(12, 6, 0), (0, 0, 0, 0));
    }

    #[test]
    fn query_keeps_cursor_context_and_clips_graphemes() {
        assert_eq!(
            text_around_cursor("hello", 2, 8, "…"),
            ("he".into(), "llo".into())
        );
        assert_eq!(
            text_around_cursor("abcdefghij", 5, 7, "…"),
            ("…cde".into(), "f…".into())
        );
        assert_eq!(
            text_around_cursor("а界e\u{301}x", 5, 4, "…"),
            ("…e\u{301}x".into(), "".into())
        );
    }
}
