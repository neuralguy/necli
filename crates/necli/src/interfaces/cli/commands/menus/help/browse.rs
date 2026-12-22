use super::{
    render::{Canvas, Rows},
    Group, Screen, Tab, Target,
};
use crate::interfaces::cli::ui::{
    overlays::{menu_row, search_surface},
    text_layout::{clip_visible, visible_width},
};
use ratatui::{
    style::Stylize,
    text::{Line, Span},
};

impl Canvas<'_> {
    pub(super) fn columns(&self, mut list: Rows, detail: Rows, left: usize) -> Rows {
        list.resize_with(list.len().max(detail.len()), Line::default);
        let divider = self.icon("symbols.vertical");
        for (i, row) in list.iter_mut().enumerate() {
            let pad = left.saturating_sub(row.width()) + self.gap;
            let style = std::mem::take(&mut row.style);
            for span in &mut row.spans {
                span.style = style.patch(span.style);
            }
            row.push_span(Span::styled(
                format!("{}{divider}{}", " ".repeat(pad), " ".repeat(self.gap)),
                self.rule,
            ));
            if let Some(line) = detail.get(i) {
                for span in &line.spans {
                    row.push_span(Span::styled(
                        span.content.clone(),
                        line.style.patch(span.style),
                    ));
                }
            }
        }
        list
    }

    pub(super) fn split(&self, left: usize) -> Option<Self> {
        let gutter = self.gap * 2 + visible_width(&self.icon("symbols.vertical"));
        if self.width < self.limit("limits.help_split_width") || left + gutter >= self.width {
            return None;
        }
        Some(Self {
            width: self.width - left - gutter,
            ..*self
        })
    }

    fn preview(&self, item: Target, budget: usize) -> Rows {
        let catalog = &self.guide.catalog;
        let mut rows = vec![];
        match item {
            Target::Group(group) => {
                let card = catalog.group(group);
                self.text(&mut rows, &card.body, self.accent);
                if matches!(group, Group::Start | Group::Reference) {
                    self.space(&mut rows);
                }
                if group == Group::Reference {
                    for tab in Tab::ALL {
                        let name = self.tr(&format!("tour.{tab:?}"));
                        let count = catalog.entries(tab).len();
                        rows.push(Line::from(vec![
                            Span::styled(format!("{count:>2}  "), self.info),
                            Span::styled(name, self.normal),
                        ]));
                    }
                } else {
                    let topics = group.topics();
                    for (i, &topic) in topics.iter().enumerate() {
                        let mark = if i + 1 == topics.len() {
                            "symbols.tree_last"
                        } else {
                            "symbols.tree_branch"
                        };
                        rows.push(Line::from(vec![
                            Span::styled(self.icon(mark), self.rule),
                            Span::styled(catalog.topic(topic).title.clone(), self.normal),
                        ]));
                    }
                    if group == Group::Start && !self.compact {
                        self.space(&mut rows);
                        self.text(&mut rows, self.tr("tour.safe"), self.dim);
                    }
                }
            }
            Target::Lesson(topic) => {
                if matches!(self.guide.nav.view.screen, Screen::Search(_)) {
                    self.text(&mut rows, &catalog.group(topic.group()).title, self.accent);
                } else if budget > self.limit("limits.help_preview_rows") {
                    self.text(&mut rows, &catalog.topic(topic).title, self.accent);
                }
                self.text(&mut rows, catalog.summary(item), self.normal);
                if !topic.actions().is_empty() {
                    self.space(&mut rows);
                    self.text(
                        &mut rows,
                        topic.actions().join(&self.icon("symbols.separator")),
                        self.info,
                    );
                }
            }
            Target::Entry(tab, i) => {
                let entry = &catalog.entries(tab)[i];
                self.text(&mut rows, self.tr(&format!("tour.{tab:?}")), self.accent);
                self.text(&mut rows, catalog.summary(item), self.normal);
                if let Some((_, examples)) = entry.body.split_once("@examples\n") {
                    self.space(&mut rows);
                    for example in examples.lines().take_while(|line| !line.starts_with('@')) {
                        self.text(&mut rows, example, self.info);
                    }
                }
            }
        }
        if rows.len() > budget && budget > 0 {
            rows.truncate(budget);
            let last = &mut rows[budget - 1];
            let text = last.to_string();
            *last = Line::styled(
                format!(
                    "{}…",
                    clip_visible(text.trim_end(), self.width.saturating_sub(1), "")
                ),
                self.dim,
            );
        }
        rows
    }

    fn cheat_sheet(&self, budget: usize) -> Rows {
        let catalog = &self.guide.catalog;
        let left = (self.width / 2).saturating_sub(self.gap);
        let Some(right) = self.split(left) else {
            return vec![];
        };
        let table = |heading: &str, pairs: [(&str, &str); 4], width: usize| {
            let column = pairs
                .iter()
                .map(|(key, _)| visible_width(key))
                .max()
                .unwrap()
                + self.gap;
            let mut rows = vec![Line::styled(self.tr(heading), self.normal.bold())];
            for (key, action) in pairs {
                let label = self.tr(action);
                if column + visible_width(&label) > width {
                    return vec![];
                }
                rows.push(Line::from(vec![
                    Span::styled(key.to_owned(), self.info),
                    Span::raw(" ".repeat(column - visible_width(key))),
                    Span::styled(label, self.dim),
                ]));
            }
            rows
        };
        let commands = table(
            "tour.popular",
            [
                ("/api", "tour.api"),
                ("/models", "help.models"),
                ("/new", "help.new"),
                ("/sessions", "tour.sessions"),
            ],
            left,
        );
        let keys = table(
            "tour.shortcuts",
            [
                (catalog.shortcut("mode"), "tour.switch"),
                (catalog.shortcut("newline"), "tour.newline"),
                (catalog.shortcut("replay"), "tour.replay"),
                (catalog.shortcut("interrupt"), "keybinds.interrupt"),
            ],
            right.width,
        );
        if commands.is_empty() || keys.is_empty() || budget < commands.len() + 2 {
            return vec![];
        }
        let mut rows = vec![self.divider(), Line::default()];
        rows.extend(self.columns(commands, keys, left));
        rows
    }

    pub(super) fn browse(&self, budget: usize) -> Rows {
        let guide = self.guide;
        let catalog = &guide.catalog;
        let view = &guide.nav.view;
        let home = matches!(view.screen, Screen::Home);
        let search = matches!(view.screen, Screen::Search(_));
        let targets;
        let entries = match &view.screen {
            Screen::Home => {
                targets = Group::ALL.map(Target::Group).to_vec();
                &targets
            }
            Screen::Index(group) => {
                targets = group.topics().iter().copied().map(Target::Lesson).collect();
                &targets
            }
            Screen::Search(_) => &catalog.matches,
            _ => unreachable!(),
        };
        let mut rows = vec![];
        if budget > 1 && (home || search) {
            let (query, hint) = match &view.screen {
                Screen::Search(query) => (query.as_str(), "tour.placeholder"),
                _ => ("", "tour.find"),
            };
            rows.push(search_surface(
                query,
                guide.cursor.get(),
                &self.tr(hint),
                self.width,
                guide.settings.as_ref(),
            ));
            if budget > rows.len() + 1 {
                self.space(&mut rows);
            }
        }
        if entries.is_empty() {
            self.text(&mut rows, self.tr("tour.empty"), self.dim);
            return rows;
        }
        let selected = view.selected;
        let title = home && budget.saturating_sub(rows.len()) > entries.len();
        let left = if home {
            self.limit("limits.help_list_width")
        } else {
            let max_title = entries
                .iter()
                .map(|&item| visible_width(catalog.label(item)))
                .max()
                .unwrap();
            (max_title + self.gap * 2 + 2).max(self.limit("limits.help_list_width"))
        }
        .min(self.width / 2);
        let detail = self.split(left);
        let mut list = Vec::new();
        if title {
            rows.push(Line::styled(
                self.tr("help.overview_hint"),
                self.normal.bold(),
            ));
        }
        let available = budget.saturating_sub(rows.len());
        let mut slots = available;
        if detail.is_none() && !home {
            slots = slots.saturating_sub(self.limit("limits.help_preview_rows") + 1);
        }
        let count = slots.max(1).min(entries.len());
        guide.page.set(count);
        let start = selected
            .saturating_sub(count / 2)
            .min(entries.len() - count);
        for (i, &item) in entries.iter().enumerate().skip(start).take(count) {
            let mut cells = vec![];
            if !search {
                cells.push(Span::styled(format!("{}  ", i + 1), self.dim));
            }
            cells.push(Span::raw(catalog.label(item).to_owned()));
            list.push(menu_row(
                cells,
                if detail.is_some() { left } else { self.width },
                selected == i,
                0,
                guide.settings.as_ref(),
            ));
        }
        if let Some(panel) = detail {
            let preview = panel.preview(entries[selected], available);
            rows.extend(self.columns(list, preview, left));
            if home {
                let height = Group::ALL.iter().map(|g| g.topics().len()).max().unwrap() + 1;
                let sheet = self.cheat_sheet(available.saturating_sub(height));
                if !sheet.is_empty() {
                    rows.resize_with(budget - available + height, Line::default);
                    rows.extend(sheet);
                }
            }
        } else {
            rows.extend(list);
            if rows.len() < budget {
                if rows.len() + 1 < budget {
                    rows.push(self.divider());
                }
                if home {
                    self.text(&mut rows, catalog.summary(entries[selected]), self.info);
                } else {
                    rows.extend(self.preview(entries[selected], budget - rows.len()));
                }
            }
        }
        rows
    }
}
