use super::{
    render::{Canvas, Rows},
    Group, Topic, PERMISSION_CHOICES,
};
use crate::interfaces::cli::ui::{
    overlays::{frame_lines, input_surface, menu_row},
    text_layout::{rich_wrapped_line, visible_width},
};
use ratatui::{
    style::Stylize,
    text::{Line, Span},
};

pub(super) const FILES: [&str; 3] = ["main.rs", "config.rs", "auth.rs"];

impl Canvas<'_> {
    fn pointer(&self, rows: &mut Rows, label: &str) {
        let prefix = self.icon("symbols.tree_last");
        let indent = visible_width(&prefix);
        let width = self.width.saturating_sub(indent);
        let wrapped = rich_wrapped_line(&Line::raw(label), width);
        for (i, mut line) in wrapped.into_iter().enumerate() {
            let lead = if i == 0 {
                prefix.clone()
            } else {
                " ".repeat(indent)
            };
            line.spans.insert(0, Span::styled(lead, self.rule));
            rows.push(line.style(self.info));
        }
    }

    fn flow(&self, rows: &mut Rows, steps: &[String], active: usize) {
        let inline = steps.iter().map(|s| visible_width(s)).sum::<usize>() + (steps.len() - 1) * 3
            <= self.width;
        let mut row = Line::default();
        for (i, label) in steps.iter().enumerate() {
            let style = if i == active {
                self.accent
            } else if i < active {
                self.good
            } else {
                self.dim
            };
            if inline {
                if i > 0 {
                    row.push_span(Span::styled(" → ", self.rule));
                }
                row.push_span(Span::styled(label.clone(), style));
            } else {
                if i > 0 && !self.compact {
                    self.text(rows, "  ↓", self.rule);
                }
                let mark = if i == active {
                    "▶"
                } else if i < active {
                    "✓"
                } else {
                    "○"
                };
                self.text(rows, format!("{mark} {label}"), style);
            }
        }
        if inline {
            rows.push(row);
        }
    }

    fn map(&self, rows: &mut Rows, topic: Topic) {
        use Topic::*;
        let catalog = &self.guide.catalog;
        let mode = if topic == Mode {
            self.guide.nav.view.selected
        } else {
            0
        };
        let mode_label = self.icon(
            [
                "symbols.mode_agent",
                "symbols.mode_planning",
                "symbols.mode_swarm",
            ][mode],
        );
        let chat = &catalog.topic(Chat).steps;
        let narrow = self.width < self.limit("limits.help_diagram_width");
        let mut display = |parts: &[(Topic, &str)]| {
            let mut row = Line::default();
            let mut arrow = None;
            for &(part, text) in parts {
                if !row.spans.is_empty() {
                    row.push_span(Span::styled(self.icon("symbols.separator"), self.rule));
                }
                if part == topic && arrow.is_none() {
                    arrow = Some(row.width());
                }
                row.push_span(Span::styled(
                    text.to_owned(),
                    if part == topic {
                        self.accent.underlined()
                    } else {
                        self.dim
                    },
                ));
            }
            let prefix = if arrow.is_some() { "▶ " } else { "  " };
            row.spans.insert(
                0,
                Span::styled(
                    prefix,
                    if arrow.is_some() {
                        self.accent
                    } else {
                        self.rule
                    },
                ),
            );
            let fits = row.width() <= self.width;
            rows.extend(rich_wrapped_line(&row, self.width));
            if let Some(col) = arrow.filter(|_| !self.compact) {
                let label = &catalog.topic(topic).title;
                let offset = if fits {
                    col.min(self.width.saturating_sub(visible_width(label) + 6))
                } else {
                    0
                };
                self.text(
                    rows,
                    format!("  {}└─ {label}", " ".repeat(offset)),
                    self.info,
                );
            }
        };
        let prompt = self.icon("symbols.prompt");
        if !self.compact || matches!(topic, Chat | Tools) {
            display(&[(Chat, &format!("{prompt} {}", chat[0]))]);
            display(&[(Tools, &format!("✓ {}", catalog.topic(Tools).steps[0]))]);
            display(&[(Chat, &chat[1])]);
        }
        if !self.compact || topic == Queue {
            display(&[(Queue, &format!("1  {}", catalog.topic(Queue).steps[0]))]);
        }
        let bar = format!(
            "{}{} 25%",
            self.icon("symbols.progress_filled"),
            self.icon("symbols.progress_empty").repeat(3)
        );
        let status = [
            (Model, "[demo]"),
            (Context, bar.as_str()),
            (Cost, "$0.15"),
            (Git, "main +2"),
        ];
        if !self.compact || matches!(topic, Model | Context | Cost | Git) {
            for chunk in status.chunks(if narrow { 2 } else { status.len() }) {
                display(chunk);
            }
        }
        if !self.compact || matches!(topic, Mode | Input) {
            display(&[
                (Mode, &mode_label),
                (
                    Input,
                    &format!("{prompt} {}", catalog.topic(Input).steps[0]),
                ),
            ]);
        }
        let actions: &[&str] = match topic {
            Input => &["submit", "newline"],
            Mode => &["mode"],
            Tools => &["replay", "interrupt"],
            Queue => &["previous"],
            _ => &[],
        };
        if !actions.is_empty() {
            rows.push(self.divider());
        }
        if topic == Mode {
            self.text(rows, &catalog.topic(Mode).steps[mode], self.accent);
        }
        for &name in actions {
            self.text(
                rows,
                format!(
                    "{}  →  {}",
                    catalog.shortcut(name),
                    self.tr(&format!("keybinds.{name}"))
                ),
                self.info,
            );
        }
    }

    fn branching(&self, rows: &mut Rows, steps: &[String], step: usize, agents: bool) {
        self.text(rows, &steps[0], self.accent);
        if !agents && step == 0 {
            self.text(rows, "  │", self.rule);
            self.text(rows, format!("  └─ {}", steps[1]), self.normal);
            self.pointer(rows, "/branch");
            return;
        }
        for (i, label) in steps[1..3].iter().enumerate() {
            let style = if !agents || step == i + 1 {
                self.accent
            } else {
                self.dim
            };
            let fork = if i == 0 || agents { "├" } else { "└" };
            self.text(rows, format!("  {fork}──▶ {label}"), style);
        }
        if agents {
            self.text(
                rows,
                format!("  └─▶ {}", steps[3]),
                if step == 3 {
                    self.good.bold()
                } else {
                    self.dim
                },
            );
        }
    }

    fn progress(&self, rows: &mut Rows, label: &str, percent: usize) {
        let width = self
            .limit("limits.progress_bar_width")
            .min(self.width.saturating_sub(6));
        let done = width * percent / 100;
        self.text(rows, label, self.dim);
        rows.push(Line::from(vec![
            Span::styled(self.icon("menu_icons.bar_filled").repeat(done), self.accent),
            Span::styled(
                self.icon("menu_icons.bar_empty").repeat(width - done),
                self.rule,
            ),
            Span::styled(format!(" {percent}%"), self.normal),
        ]));
    }

    fn catalog_status(&self, rows: &mut Rows) {
        use super::Probe;
        let guide = self.guide;
        match &guide.probe {
            Probe::Idle => self.text(rows, self.tr("tour.offline"), self.dim),
            Probe::Pending(_) => self.text(rows, self.tr("tour.checking"), self.info),
            Probe::Complete(Ok(count)) => self.text(
                rows,
                format!("{}: {count}", self.tr("tour.received")),
                self.good,
            ),
            Probe::Complete(Err(error)) => self.text(
                rows,
                format!("{}: {error}", self.tr("tour.failed")),
                self.bad,
            ),
        }
        if !guide.preview && !matches!(guide.probe, Probe::Pending(_)) {
            if let Some(id) = &guide.catalog.discovery_id {
                self.text(
                    rows,
                    format!("T  ↗  {}  ·  {id}", self.tr("tour.probe")),
                    self.info,
                );
            }
        }
    }

    fn settings(&self, rows: &mut Rows, topic: Topic, selected: usize) {
        let catalog = &self.guide.catalog;
        let card = catalog.topic(topic);
        if topic.group() == Group::Faq {
            match topic {
                Topic::Silent | Topic::Missing => {
                    for &(check, ok) in &catalog.checks {
                        let (mark, style, value) = if ok {
                            ("✓", self.good, "common.yes")
                        } else {
                            ("!", self.warn, "common.no")
                        };
                        self.text(
                            rows,
                            format!("{mark}  {}: {}", self.tr(check), self.tr(value)),
                            style,
                        );
                    }
                    self.catalog_status(rows);
                }
                Topic::Write | Topic::Prompts => {
                    self.text(rows, format!("/sandbox  →  {}", catalog.scope), self.info);
                    let disabled = if catalog.disabled.is_empty() {
                        self.tr("tour.none")
                    } else {
                        catalog.disabled.join(", ")
                    };
                    self.text(
                        rows,
                        format!("{}: {disabled}", self.tr("tour.disabled")),
                        self.dim,
                    );
                }
                Topic::Network => {
                    self.text(
                        rows,
                        format!(
                            "{}: {}",
                            self.tr("tour.proxy"),
                            self.tr(if catalog.proxy {
                                "common.set"
                            } else {
                                "common.not_set"
                            })
                        ),
                        self.info,
                    );
                    self.catalog_status(rows);
                }
                Topic::Full => self.pointer(rows, "/compress  ·  /new"),
                Topic::Resume => self.pointer(rows, "/sessions  →  Ctrl+A  →  Ctrl+P"),
                _ => unreachable!(),
            }
        }
        let menus = topic.actions();
        if !menus.is_empty() {
            if topic.group() == Group::Faq {
                self.space(rows);
            }
            let column = menus.iter().map(|name| name.len()).max().unwrap();
            for (i, &menu) in menus.iter().enumerate() {
                let title = match menu {
                    "/api" => self.tr("tour.api"),
                    "/models" => self.tr("menu.model_title"),
                    "/permissions" => self.tr("perms.title"),
                    "/prompts" => self.tr("prompt.title"),
                    "/autoprune" => self.tr("tour.cleanup"),
                    _ => self.tr(&format!("{}.title", &menu[1..])),
                };
                rows.push(menu_row(
                    vec![
                        Span::styled(format!("{menu:column$}"), self.info),
                        Span::raw(" ".repeat(self.gap)),
                        Span::raw(title),
                    ],
                    self.width,
                    i == selected,
                    0,
                    self.guide.settings.as_ref(),
                ));
            }
            if let Some(step) = card.steps.get(selected) {
                self.pointer(rows, step);
            }
        }
    }

    pub fn scene(&self, topic: Topic) -> Rows {
        let guide = self.guide;
        let selected = guide.nav.view.selected;
        let card = guide.catalog.topic(topic);
        let mut rows = vec![];
        if !topic.practice() {
            self.space(&mut rows);
            self.text(&mut rows, &card.body, self.normal);
            self.space(&mut rows);
            self.settings(&mut rows, topic, selected);
            return rows;
        }
        let framed = !self.compact && self.width > self.limit("limits.help_diagram_width").max(4);
        let label = self.tr("tour.demo");
        if !framed {
            let intro = Line::from(vec![
                Span::styled(format!("{label}  ·  "), self.info),
                Span::styled(card.body.clone(), self.normal),
            ]);
            rows.extend(rich_wrapped_line(&intro, self.width));
            rows.extend(self.example(topic));
            return rows;
        }
        self.space(&mut rows);
        self.text(&mut rows, &card.body, self.normal);
        self.space(&mut rows);
        let panel = Self {
            width: self.width - 4,
            ..*self
        };
        rows.extend(frame_lines(
            Some(&label),
            "",
            &mut panel.example(topic),
            self.width,
            None,
            guide.settings.as_ref(),
        ));
        rows
    }

    fn example(&self, topic: Topic) -> Rows {
        use Topic::*;
        let guide = self.guide;
        let view = &guide.nav.view;
        let selected = view.selected;
        let step = view.step;
        let steps = &guide.catalog.topic(topic).steps;
        let mut rows = vec![];
        match topic {
            Input | Mode | Chat | Tools | Model | Context | Cost | Git | Queue => {
                self.map(&mut rows, topic);
            }
            Welcome => {
                self.flow(&mut rows, steps, step);
                self.space(&mut rows);
                self.text(&mut rows, self.tr("tour.safe"), self.dim);
            }
            Connect => {
                self.text(&mut rows, "/api", self.accent);
                for (i, key) in ["api.add_provider", "api.chatgpt_connect"]
                    .iter()
                    .enumerate()
                {
                    rows.push(self.choice(self.tr(key), i == selected));
                }
                self.pointer(&mut rows, &steps[selected]);
                if step > 0 {
                    self.text(&mut rows, "/api  →  /models  →  demo-model", self.good);
                }
                if guide.catalog.checks.contains(&("tour.model", true)) {
                    self.text(&mut rows, format!("✓ {}", self.tr("tour.model")), self.good);
                }
            }
            Task | Web | Review => {
                let mode = if topic == Task {
                    "symbols.mode_planning"
                } else {
                    "symbols.mode_agent"
                };
                let prompt = format!(
                    "{}  {} {}",
                    self.icon(mode),
                    self.icon("symbols.prompt"),
                    steps[0]
                );
                self.text(&mut rows, prompt, self.accent);
                if step > 0 {
                    self.space(&mut rows);
                }
                let declined = topic == Review && PERMISSION_CHOICES[selected].1.is_empty();
                for (i, line) in steps.iter().enumerate().skip(1).take(step) {
                    if declined && i == 1 {
                        self.text(&mut rows, self.tr("tour.timeout"), self.warn);
                    } else if declined {
                        self.text(&mut rows, self.tr("tour.retry"), self.normal);
                    } else if i + 1 == steps.len() {
                        self.text(&mut rows, line, self.normal.bold());
                    } else {
                        self.text(&mut rows, format!("  ✓ {line}"), self.good);
                    }
                }
                if guide.animation.is_some() && topic != Review {
                    self.pointer(&mut rows, &guide.catalog.topic(Tools).title);
                }
                if topic == Task {
                    self.space(&mut rows);
                    self.text(
                        &mut rows,
                        format!(
                            "{}  →  {}",
                            guide.catalog.shortcut("interrupt"),
                            self.tr("keybinds.interrupt")
                        ),
                        self.dim,
                    );
                }
            }
            Consent => {
                if self.compact {
                    self.text(&mut rows, "src/main.rs   timeout: 10 → 30", self.accent);
                } else {
                    self.text(&mut rows, &steps[0], self.accent);
                    self.text(&mut rows, "src/main.rs", self.dim);
                    self.text(&mut rows, "− let timeout = 10;", self.bad);
                    self.text(&mut rows, "+ let timeout = 30;", self.good);
                    self.space(&mut rows);
                }
                for (i, (label, _)) in PERMISSION_CHOICES.iter().enumerate() {
                    rows.push(self.choice(self.tr(label), i == selected));
                }
                let hint = PERMISSION_CHOICES[selected].1;
                if step == 0 {
                    let hint = if hint.is_empty() { "tour.reject" } else { hint };
                    self.pointer(&mut rows, &self.tr(hint));
                } else if hint.is_empty() {
                    self.text(&mut rows, &steps[1], self.warn);
                } else {
                    self.text(&mut rows, &steps[2], self.good);
                }
            }
            Project => {
                self.text(&mut rows, self.tr("tour.vague"), self.dim);
                self.text(&mut rows, &steps[0], self.bad);
                if step > 0 {
                    self.text(&mut rows, self.tr("tour.wide"), self.info);
                    self.text(&mut rows, &steps[1], self.accent);
                }
                if step > 1 {
                    self.pointer(&mut rows, &steps[2]);
                }
            }
            Files => {
                let file = if step == 0 { "" } else { FILES[selected] };
                let prompt = format!("{} @src/{file}", steps[0]);
                rows.push(input_surface(
                    &prompt,
                    prompt.chars().count(),
                    "",
                    self.width,
                    &self.icon("symbols.prompt"),
                    guide.settings.as_ref(),
                ));
                if step == 0 {
                    for (i, name) in FILES.iter().enumerate() {
                        rows.push(self.choice(*name, i == selected));
                    }
                } else {
                    self.pointer(&mut rows, &steps[1]);
                }
            }
            Images => {
                self.text(
                    &mut rows,
                    format!("{}  →  [image1]", guide.catalog.shortcut("paste_image")),
                    self.info,
                );
                self.text(&mut rows, format!("❯ {} [image1]", steps[0]), self.accent);
                if step > 0 {
                    self.pointer(&mut rows, &steps[1]);
                }
            }
            Documents | Automation => {
                let names: &[&str] = if topic == Documents {
                    &["DOCX", "PPTX", "PDF"]
                } else {
                    &["run", "serve"]
                };
                for (i, &name) in names.iter().enumerate() {
                    rows.push(self.choice(name, i == selected));
                }
                self.pointer(&mut rows, &steps[selected]);
                if step > 0 {
                    let output = if topic == Documents {
                        [
                            "report.docx  →  final.docx",
                            "report.docx  →  final.pptx",
                            "report.pdf  →  final.pdf",
                        ][selected]
                    } else {
                        ["prompt  →  stdout", "GET /health  →  HTTP 200"][selected]
                    };
                    self.text(&mut rows, output, self.good);
                }
            }
            Branch | Agents => self.branching(&mut rows, steps, step, topic == Agents),
            Compress => {
                self.progress(&mut rows, &steps[0], 87);
                self.pointer(&mut rows, "/compress");
                if step > 0 {
                    self.progress(&mut rows, &steps[1], 33);
                    self.text(&mut rows, &steps[2], self.good);
                }
            }
            Routing => {
                for (i, key) in [
                    "routers.sequential",
                    "routers.parallel",
                    "routers.automatic",
                ]
                .iter()
                .enumerate()
                {
                    rows.push(self.choice(self.tr(key), selected == i));
                }
                self.pointer(&mut rows, &steps[selected]);
                self.space(&mut rows);
                let route = match selected {
                    0 => ["A", "A ×  →  B", "A ×  →  B ✓"],
                    1 => ["A + B", "A …  │  B ✓", "B ✓"],
                    _ => ["?", "A / B  →  B", "B ✓"],
                };
                self.text(
                    &mut rows,
                    format!("{}  →  {}", self.tr("tour.request"), route[step]),
                    self.accent,
                );
                if step == 2 {
                    self.pointer(&mut rows, &self.tr("tour.reply"));
                }
            }
            Sources => {
                let mut order = steps.clone();
                if step > 0 {
                    order[..=selected].rotate_right(1);
                }
                self.flow(&mut rows, &order, if step > 0 { 0 } else { selected });
                if step == 0 {
                    self.pointer(&mut rows, &format!("{}  ↑", order[selected]));
                } else {
                    self.pointer(&mut rows, &format!("1  ·  {}", order[0]));
                }
            }
            _ => unreachable!(),
        }
        rows
    }
}
