use super::{Group, Guide, Screen, Tab, Topic};
use crate::interfaces::cli::ui::{
    overlays::{color_role, localize, menu_row, symbol},
    text_layout::{clip_visible, rich_wrapped_line, visible_width},
};
use ratatui::{
    style::{Style, Stylize},
    text::{Line, Span, Text},
};
use serde_json::Value;

pub(super) type Rows = Vec<Line<'static>>;

#[derive(Clone, Copy)]
pub(super) struct Canvas<'a> {
    pub guide: &'a Guide,
    pub width: usize,
    pub gap: usize,
    pub compact: bool,
    pub accent: Style,
    pub normal: Style,
    pub dim: Style,
    pub rule: Style,
    pub good: Style,
    pub bad: Style,
    pub info: Style,
    pub warn: Style,
}

impl Guide {
    pub(super) fn frame(&self, width: usize) -> Text<'static> {
        let settings = self.settings.as_ref();
        let size = |key| settings.get(key, Value::Null).as_u64().unwrap_or_default() as usize;
        let style = |key| color_role(settings, key);
        let rows = self.rows.get();
        let indent = size("spacing.menu_indent").min(width / 4);
        let canvas = Canvas {
            guide: self,
            width: width
                .saturating_sub(indent * 2)
                .min(size("limits.max_width"))
                .max(1),
            gap: size("spacing.menu_column_gap").min(width / 4),
            compact: rows <= size("limits.help_compact_rows"),
            accent: style("accent").bold(),
            normal: style("fg_primary"),
            dim: style("dim_text"),
            rule: style("muted"),
            good: style("success"),
            bad: style("error"),
            info: style("info"),
            warn: style("warning"),
        };
        let mut lines = canvas.layout(rows);
        for line in &mut lines {
            let style = std::mem::take(&mut line.style);
            for span in &mut line.spans {
                span.style = style.patch(span.style);
            }
            line.spans.insert(0, Span::raw(" ".repeat(indent)));
        }
        Text::from(lines)
    }
}

impl Canvas<'_> {
    pub fn tr(&self, key: &str) -> String {
        localize(self.guide.settings.as_ref(), key)
    }
    pub fn icon(&self, key: &str) -> String {
        symbol(self.guide.settings.as_ref(), key, "")
    }
    pub fn limit(&self, key: &str) -> usize {
        self.guide
            .settings
            .get(key, Value::Null)
            .as_u64()
            .unwrap_or_default() as usize
    }
    pub fn text(&self, rows: &mut Rows, text: impl Into<String>, style: Style) {
        rows.extend(rich_wrapped_line(
            &Line::styled(text.into(), style),
            self.width,
        ));
    }
    pub fn space(&self, rows: &mut Rows) {
        if !self.compact {
            rows.push(Line::default());
        }
    }
    pub fn choice(&self, label: impl Into<String>, active: bool) -> Line<'static> {
        menu_row(
            vec![Span::raw(label.into())],
            self.width,
            active,
            0,
            self.guide.settings.as_ref(),
        )
    }
    pub(super) fn divider(&self) -> Line<'static> {
        Line::styled("─".repeat(self.width), self.rule)
    }

    fn heading(&self) -> Line<'static> {
        let guide = self.guide;
        let catalog = &guide.catalog;
        let view = &guide.nav.view;
        let position = |n, count| format!("{}/{}", n + 1, count);
        let mut parent = None;
        let (label, suffix) = match &view.screen {
            Screen::Home => (
                format!(
                    "{} {}",
                    self.icon("menu_icons.overview"),
                    self.tr("help.overview_title")
                ),
                format!("Tab  {}", self.tr("tour.Commands")),
            ),
            Screen::Index(group) => (
                catalog.group(*group).title.clone(),
                position(view.selected, group.topics().len()),
            ),
            Screen::Lesson(topic) => {
                let group = topic.group();
                parent = Some(&catalog.group(group).title);
                (
                    catalog.topic(*topic).title.clone(),
                    position(topic.position(), group.topics().len()),
                )
            }
            Screen::Search(_) => {
                let count = catalog.matches.len();
                let suffix = if count == 0 {
                    String::new()
                } else {
                    position(view.selected, count)
                };
                (self.tr("tour.search"), suffix)
            }
            Screen::Reference(tab) => (
                catalog.group(Group::Reference).title.clone(),
                position(view.selected, catalog.entries(*tab).len()),
            ),
        };
        let mut row = Line::default();
        let suffix = if visible_width(&label) + visible_width(&suffix) + self.gap > self.width
            && matches!(view.screen, Screen::Home)
        {
            String::new()
        } else {
            suffix
        };
        let room = self.width.saturating_sub(visible_width(&suffix) + self.gap);
        if let Some(parent) = parent {
            let path = format!("{parent}  ›  ");
            if visible_width(&path) + visible_width(&label) <= room {
                row.push_span(Span::styled(path, self.dim));
            }
        }
        row.push_span(Span::styled(
            clip_visible(&label, room.saturating_sub(row.width()), "…"),
            self.accent,
        ));
        let fill = self
            .width
            .saturating_sub(row.width() + visible_width(&suffix));
        if fill > self.gap * 2 {
            row.push_span(Span::styled(
                format!(
                    "{}{}{}",
                    " ".repeat(self.gap),
                    "─".repeat(fill - self.gap * 2),
                    " ".repeat(self.gap)
                ),
                self.rule,
            ));
        } else {
            row.push_span(Span::raw(" ".repeat(fill)));
        }
        row.push_span(Span::styled(suffix, self.dim));
        row
    }

    fn footer(&self) -> Rows {
        let guide = self.guide;
        let view = &guide.nav.view;
        let mut keys = vec![];
        let select = ("↑↓", self.tr("tour.select"));
        match view.screen {
            Screen::Home | Screen::Index(_) | Screen::Search(_) => {
                if guide.current().is_some() {
                    keys.push(select);
                    keys.push(("Enter", self.tr("tour.read")));
                }
            }
            Screen::Lesson(topic) => {
                keys.push(("←→", self.tr("tour.browse")));
                if topic == Topic::Mode {
                    keys.push(("Tab", self.tr("tour.mode")));
                } else if guide.options(topic) > 0 {
                    keys.push(select);
                }
                if topic != Topic::Mode && topic.actions().is_empty() {
                    let enter = if guide.animation.is_some() {
                        "tour.skip"
                    } else if topic == Topic::Review && view.step > 0 {
                        "tour.ready"
                    } else if topic == Topic::Queue || topic.group() == Group::Faq {
                        "tour.back"
                    } else if topic.group() == Group::Map
                        || topic.group() == Group::Start && view.step > 0
                    {
                        "tour.next"
                    } else if view.step > 0 && guide.last_step(topic) == 1 {
                        "tour.reset"
                    } else if view.step > 0 {
                        "tour.again"
                    } else if topic == Topic::Files {
                        "tour.attach"
                    } else if topic == Topic::Consent || topic == Topic::Connect {
                        "tour.try"
                    } else {
                        "tour.play"
                    };
                    keys.push(("Enter", self.tr(enter)));
                }
            }
            Screen::Reference(_) => {
                keys.push(("Tab", self.tr("tour.tabs")));
                keys.push(select);
            }
        }
        if let Some(menu) = guide.destination().filter(|_| guide.animation.is_none()) {
            let key = if matches!(view.screen, Screen::Lesson(t) if t.actions().is_empty()) {
                "O"
            } else {
                "Enter"
            };
            keys.push((key, format!("↗ {menu}")));
        }
        if guide.maximum.get() > 0 {
            keys.push(("Pg↑↓", self.tr("tour.scroll")));
        }
        if !matches!(view.screen, Screen::Search(_)) {
            keys.push(("/", self.tr("tour.search")));
        }
        keys.push((
            "Esc",
            self.tr(if guide.animation.is_some() {
                "tour.stop"
            } else if guide.nav.history.is_empty() {
                "tour.close"
            } else {
                "tour.back"
            }),
        ));
        let widths = keys
            .iter()
            .map(|(key, action)| visible_width(key) + 1 + visible_width(action))
            .collect::<Vec<_>>();
        let labels = widths.iter().sum::<usize>();
        let gaps = keys.len() - 1;
        let mut sep = self.icon("symbols.separator");
        if labels + gaps * visible_width(&sep) > self.width
            && labels + gaps * self.gap <= self.width
        {
            sep = " ".repeat(self.gap);
        }
        let gap = visible_width(&sep);
        let total = labels + gaps * gap;
        let mut lines = vec![];
        let mut row = Line::default();
        for ((key, action), cells) in keys.into_iter().zip(widths) {
            if row.width() > 0 {
                let next = row.width() + gap + cells;
                let balance = lines.is_empty()
                    && total > self.width
                    && total.saturating_sub(row.width() + gap) <= self.width
                    && next.abs_diff(total / 2) > row.width().abs_diff(total / 2);
                if next > self.width || balance {
                    lines.push(std::mem::take(&mut row));
                } else {
                    row.push_span(Span::styled(sep.clone(), self.rule));
                }
            }
            row.push_span(Span::styled(key, self.accent));
            row.push_span(Span::styled(format!(" {action}"), self.dim));
        }
        lines.push(row);
        lines
    }

    fn layout(&self, rows: usize) -> Rows {
        let guide = self.guide;
        let view = &guide.nav.view;
        let mut out = vec![];
        guide.maximum.set(0);
        if rows > 2 && (!matches!(view.screen, Screen::Search(_)) || rows > 3) {
            out.push(self.heading());
        }
        if let Some(message) = &guide.error {
            if rows > out.len() + 2 {
                out.push(Line::styled(
                    clip_visible(message, self.width, "…"),
                    self.bad,
                ));
            }
        }
        let remaining = rows.saturating_sub(out.len());
        let rule = !self.compact && !matches!(view.screen, Screen::Lesson(t) if t.practice());
        let mut footer = self.footer();
        let mut content;
        loop {
            let budget = remaining
                .saturating_sub(usize::from(rule) + footer.len())
                .max(1);
            let offset = view.offset.get();
            guide.page.set(budget);
            content = match view.screen {
                Screen::Home | Screen::Search(_) | Screen::Index(_) => self.browse(budget),
                Screen::Reference(tab) => self.reference(tab, budget),
                Screen::Lesson(topic) => {
                    let mut scene = self.scene(topic);
                    if !self.compact && scene.len() > budget {
                        scene = Self {
                            compact: true,
                            ..*self
                        }
                        .scene(topic);
                    }
                    self.viewport(scene, budget)
                }
            };
            content.truncate(budget);
            if guide.maximum.get() == 0 {
                break;
            }
            let with_scroll = self.footer();
            let resize = with_scroll.len() > footer.len();
            footer = with_scroll;
            if !resize {
                break;
            }
            view.offset.set(offset);
        }
        out.extend(content);
        if rule {
            out.push(self.divider());
        }
        out.extend(footer);
        out.truncate(rows);
        out
    }

    fn viewport(&self, mut lines: Rows, budget: usize) -> Rows {
        let offset = &self.guide.nav.view.offset;
        let scroll = lines.len() > budget && budget > 1;
        let visible = budget.saturating_sub(usize::from(scroll));
        let max = lines.len().saturating_sub(visible);
        self.guide.page.set(visible);
        self.guide.maximum.set(max);
        let start = offset.get().min(max);
        offset.set(start);
        let count = lines.len();
        lines.drain(..start);
        lines.truncate(visible);
        if scroll {
            let arrows = if start == 0 {
                "↓"
            } else if start == max {
                "↑"
            } else {
                "↕"
            };
            lines.push(Line::styled(
                format!("{arrows}  {}–{} / {count}", start + 1, start + visible),
                self.dim,
            ));
        }
        lines
    }

    fn reference(&self, tab: Tab, budget: usize) -> Rows {
        let guide = self.guide;
        let entries = guide.catalog.entries(tab);
        let selected = guide.nav.view.selected;
        let mut rows = vec![];
        if budget > 1 {
            let mut tabs = Line::default();
            for name in Tab::ALL {
                let label = self.tr(&format!("tour.{name:?}"));
                if tabs.width() > 0 {
                    tabs.push_span(Span::raw(" ".repeat(self.gap)));
                }
                tabs.push_span(Span::styled(
                    label,
                    if tab == name {
                        self.accent.underlined()
                    } else {
                        self.dim
                    },
                ));
            }
            if tabs.width() > self.width {
                tabs = Line::styled(
                    format!("◀ {} ▶", self.tr(&format!("tour.{tab:?}"))),
                    self.accent,
                );
            }
            rows.push(tabs);
            self.space(&mut rows);
        }
        if tab != Tab::Commands {
            if tab == Tab::Keys && rows.len() + 1 < budget {
                let scope = self.tr("keybinds.scope");
                if visible_width(&scope) <= self.width {
                    rows.push(Line::styled(scope, self.dim));
                }
            }
            rows.extend(self.table(tab, budget.saturating_sub(rows.len())));
            return rows;
        }
        let left = self.limit("limits.help_list_width").min(self.width / 2);
        let detail = self.split(left);
        let panel = detail.as_ref().unwrap_or(self);
        let mut body = Vec::new();
        let entry = &entries[selected];
        for line in entry.body.lines() {
            if let Some(section) = line.strip_prefix('@') {
                if !body.is_empty() {
                    panel.space(&mut body);
                }
                panel.text(
                    &mut body,
                    self.tr(&format!("help.section.{section}")),
                    self.info.bold(),
                );
            } else {
                panel.text(
                    &mut body,
                    line,
                    if line.starts_with('/') {
                        self.accent
                    } else {
                        self.normal
                    },
                );
            }
        }
        let slots = budget.saturating_sub(rows.len());
        if detail.is_none() {
            rows.push(self.choice(&entry.title, true));
            if slots > 1 {
                rows.extend(self.viewport(body, slots - 1));
            }
            return rows;
        }
        let count = slots.min(entries.len());
        let start = selected
            .saturating_sub(count / 2)
            .min(entries.len() - count);
        let mut list = Vec::new();
        for (i, entry) in entries.iter().enumerate().skip(start).take(count) {
            let label = if visible_width(&entry.title) + 3 > left {
                entry.title.split_whitespace().next().unwrap_or_default()
            } else {
                &entry.title
            };
            list.push(menu_row(
                vec![Span::raw(label.to_owned())],
                left,
                i == selected,
                0,
                guide.settings.as_ref(),
            ));
        }
        let content = self.viewport(body, slots);
        rows.extend(self.columns(list, content, left));
        rows
    }

    fn table(&self, tab: Tab, slots: usize) -> Rows {
        let guide = self.guide;
        let entries = guide.catalog.entries(tab);
        let selected = guide.nav.view.selected;
        let column = entries
            .iter()
            .map(|e| visible_width(&e.title))
            .max()
            .unwrap_or_default()
            .min(self.width / 2);
        let width = self.width.saturating_sub(column + self.gap + 3).max(1);
        let descriptions = entries
            .iter()
            .map(|entry| rich_wrapped_line(&Line::raw(&entry.body), width))
            .collect::<Vec<_>>();
        if descriptions[selected].len() > slots {
            let entry = &entries[selected];
            let mut rows = vec![self.choice(&entry.title, true)];
            self.text(&mut rows, &entry.body, self.normal);
            return self.viewport(rows, slots);
        }
        let mut start = selected;
        let mut end = selected + 1;
        let mut room = slots - descriptions[selected].len();
        loop {
            let above = start > 0 && descriptions[start - 1].len() <= room;
            let below = end < entries.len() && descriptions[end].len() <= room;
            if above && (!below || selected - start < end - selected) {
                start -= 1;
                room -= descriptions[start].len();
            } else if below {
                room -= descriptions[end].len();
                end += 1;
            } else {
                break;
            }
        }
        guide.page.set(end - start);
        let mut rows = Vec::with_capacity(slots - room);
        for i in start..end {
            let title = clip_visible(&entries[i].title, column, "…");
            for (j, line) in descriptions[i].iter().enumerate() {
                let name = if j == 0 { title.as_str() } else { "" };
                rows.push(menu_row(
                    vec![
                        Span::styled(name.to_owned(), self.info),
                        Span::raw(" ".repeat(column + self.gap - visible_width(name))),
                        Span::raw(line.to_string()),
                    ],
                    self.width,
                    i == selected && j == 0,
                    0,
                    guide.settings.as_ref(),
                ));
            }
        }
        rows
    }
}
