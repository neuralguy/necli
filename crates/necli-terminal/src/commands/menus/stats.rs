use super::super::definitions::contracts::CommandUi;
use crate::{
    application::{
        frontend::session_service::FrontendSessionService, sessions::service::SharedSession,
    },
    core::{
        models::primitives::JsonMap,
        ports::{
            diagnostics::DiagnosticSink, pricing::ModelStatisticsCatalog, settings::SettingsPort,
        },
    },
    interfaces::{
        cli::ui::{
            configuration::{
                i18n::{format_duration, t},
                legacy_read::{current_ui_settings, use_ui_settings},
            },
            overlay::{Overlay, OverlayProperties},
            rendering::Renderable,
            shell::ShellUpdate,
            text_layout::{clip_visible, visible_width, wrap_visible},
        },
        shared::{
            formatting::{estimated_cost, format_tokens},
            statistics::{
                clean, collect, History, Model, Point, Snapshot, Turn, Usage, PERIODS, SECTIONS,
            },
            time::format_local,
        },
    },
};
use crossterm::event::Event;
use ratatui::{
    style::{Color, Style, Stylize},
    text::{Line, Span, Text},
};
use serde_json::{json, Value};
use std::{
    cell::{Cell, RefCell},
    collections::HashMap,
    sync::Arc,
};
use tokio::sync::{mpsc::UnboundedSender, oneshot};

mod chart;

type Row = Line<'static>;
pub type StatisticsQuery = Arc<dyn Fn(Option<i64>) -> Result<JsonMap, String> + Send + Sync>;

fn tr(key: &str) -> String {
    t(&format!("stats.{key}"), &JsonMap::new()).unwrap_or_else(|_| key.into())
}

fn translated(key: &str, args: Value) -> String {
    t(&format!("stats.{key}"), args.as_object().unwrap()).unwrap_or_else(|_| key.into())
}

fn n(key: &str, value: impl Into<Value>) -> String {
    translated(key, json!({"n":value.into()}))
}

fn cap(text: &str) -> String {
    let mut chars = text.chars();
    match chars.next() {
        Some(c) => c.to_uppercase().collect::<String>() + chars.as_str(),
        None => String::new(),
    }
}

fn setting(key: &str) -> usize {
    current_ui_settings()
        .get(&format!("spacing.stats_{key}"), Value::Null)
        .as_u64()
        .unwrap_or_default() as usize
}

fn symbol(key: &str) -> String {
    current_ui_settings()
        .get(key, Value::Null)
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

fn color(role: &str) -> Option<Color> {
    let s = symbol(&format!("colors.{role}"));
    s.parse().ok().or_else(|| {
        crate::infrastructure::configuration::ui::rgb(&s).map(|[r, g, b]| Color::Rgb(r, g, b))
    })
}

fn style(role: &str) -> Style {
    color(role)
        .map(|c| Style::default().fg(c))
        .unwrap_or_default()
}

fn select() -> Style {
    color("bg_select")
        .map(|c| Style::default().bg(c))
        .unwrap_or_else(|| Style::default().reversed())
}

fn clip(text: &str, width: usize) -> String {
    clip_visible(text, width, "…")
}

fn cell(text: &str, width: usize, right: bool) -> String {
    let text = clip(text, width);
    let blanks = " ".repeat(width.saturating_sub(visible_width(&text)));
    if right {
        blanks + &text
    } else {
        text + &blanks
    }
}

fn bar(ratio: f64, width: usize, role: &str) -> Row {
    let filled = ((ratio.clamp(0., 1.) * width as f64).round() as usize)
        .max(usize::from(ratio > 0.))
        .min(width);
    Row::from(vec![
        Span::styled(symbol("menu_icons.bar_filled").repeat(filled), style(role)),
        Span::styled(
            symbol("menu_icons.bar_empty").repeat(width - filled),
            style("dim_text"),
        ),
    ])
}

fn duration(seconds: f64) -> String {
    format_duration(seconds, true, true)
}

fn joined(parts: &[String], width: usize) -> Vec<String> {
    let mut lines = Vec::new();
    let mut current = String::new();
    for part in parts.iter().filter(|s| !s.is_empty()) {
        if !current.is_empty() && visible_width(&current) + 3 + visible_width(part) > width {
            lines.push(clip(&current, width));
            current.clear();
        }
        if !current.is_empty() {
            current.push_str(" · ");
        }
        current.push_str(part);
    }
    if !current.is_empty() {
        lines.push(clip(&current, width));
    }
    lines
}

fn heading(title: &str, width: usize) -> Row {
    let text = clip(&format!("{title}  "), width);
    let remaining = width.saturating_sub(visible_width(&text));
    Row::from(vec![
        Span::styled(text, style("accent").bold()),
        Span::styled("─".repeat(remaining), style("dim_text")),
    ])
}

#[derive(Debug, Default)]
pub struct Body {
    pub head: Vec<String>,
    pub rows: Vec<(String, Row)>,
    pub foot: Vec<String>,
    pub selectable: bool,
}

impl Body {
    fn push(&mut self, line: impl Into<Row>) {
        let line = line.into();
        self.rows.push((line.to_string(), line));
    }

    pub fn plain(&self) -> String {
        self.rows
            .iter()
            .map(|(s, _)| s.as_str())
            .collect::<Vec<_>>()
            .join("\n")
    }
}

fn usage_table(s: &Snapshot, width: usize) -> Vec<Row> {
    let workers = s.subagent_input != 0 || s.subagent_output != 0 || s.subagent_cost != 0.;
    let mut rows = vec![
        vec![
            tr("overview_agent"),
            tr("overview_input"),
            tr("overview_cache"),
            tr("col_output"),
        ],
        vec![
            cap(&tr("metric_main")),
            format_tokens(s.billed_input - s.cache_read),
            format_tokens(s.cache_read),
            format_tokens(s.output),
        ],
    ];
    if workers {
        rows[0].push(tr("col_cost"));
        rows[1].push(estimated_cost(
            (!s.main_unpriced).then_some(s.total_cost - s.subagent_cost),
        ));
        rows.push(vec![
            cap(&tr("metric_subagents")),
            format_tokens(s.subagent_input - s.subagent_cache_read),
            format_tokens(s.subagent_cache_read),
            format_tokens(s.subagent_output),
            estimated_cost((!s.subagent_unpriced).then_some(s.subagent_cost)),
        ]);
    }
    let widths = |rows: &[Vec<String>]| {
        (0..rows[0].len())
            .map(|i| rows.iter().map(|row| visible_width(&row[i])).max().unwrap())
            .collect::<Vec<_>>()
    };
    let mut columns = widths(&rows);
    let gap = "  ";
    let fits = columns.iter().sum::<usize>() + gap.len() * (columns.len() - 1);
    if fits > width || width <= setting("table_width") {
        rows[0][0].clear();
        rows[1][0] = tr("overview_main_short");
        rows = (0..columns.len())
            .map(|i| rows.iter().map(|row| row[i].clone()).collect())
            .collect();
        columns = widths(&rows);
    }
    let fixed = columns[1..].iter().sum::<usize>() + gap.len() * (columns.len() - 1);
    columns[0] = width.saturating_sub(fixed);
    rows.into_iter()
        .enumerate()
        .map(|(i, row)| {
            let text = row
                .iter()
                .zip(&columns)
                .enumerate()
                .map(|(j, (text, width))| cell(text, *width, j > 0))
                .collect::<Vec<_>>()
                .join(gap);
            let paint = if i == 0 {
                style("dim_text")
            } else {
                Style::default()
            };
            Row::styled(clip(&text, width), paint)
        })
        .collect()
}

pub fn section_session(
    s: &Snapshot,
    width: usize,
    navigation: &str,
    budget: Option<usize>,
) -> Body {
    let mut body = Body::default();
    let height = budget.unwrap_or(usize::MAX);
    let min_width = setting("min_width").max(visible_width(&tr("overview_empty_action")));
    if width < min_width || height < 4 {
        let label = if width < min_width {
            n("overview_min_width", min_width)
        } else {
            tr("overview_min_height")
        };
        body.push(clip(&label, width));
        return body;
    }
    let dim = style("dim_text");
    let turns = s.turn_count();
    let summary = [
        estimated_cost(s.estimate()),
        n("tokens_count", format_tokens(s.tokens())),
        n("count_turn", turns),
        translated("overview_elapsed", json!({"duration":duration(s.elapsed)})),
    ];
    let ratio = if s.context_limit > 0 {
        s.context_used as f64 / s.context_limit as f64
    } else {
        0.
    };
    let (role, warning) = if ratio >= 1. {
        ("error", tr("overview_context_full"))
    } else if ratio >= 0.85 {
        ("warning", tr("overview_context_low"))
    } else {
        ("accent", String::new())
    };
    let size = if s.context_limit > 0 {
        format!(
            "{} / {}  {:.0}%",
            format_tokens(s.context_used),
            format_tokens(s.context_limit),
            ratio * 100.
        )
    } else {
        format!("{} / —", format_tokens(s.context_used))
    };
    let mut context = vec![];
    if s.context_limit > 0 {
        context.push(n(
            "overview_context_free",
            format_tokens((s.context_limit - s.context_used).max(0)),
        ));
    }
    context.push(n("overview_compressions", s.compression_count));
    let mut details = vec![];
    let input = s.billed_input + s.subagent_input;
    if input > 0 {
        let percent = (s.cache_read + s.subagent_cache_read) as f64 / input as f64 * 100.;
        details.push(translated(
            "overview_cache_share",
            json!({"pct":format!("{percent:.1}")}),
        ));
    }
    if turns > 1 && s.estimate().is_some() {
        details.push(translated(
            "overview_cost_turn",
            json!({"cost":estimated_cost(s.estimate().map(|v| v / turns as f64))}),
        ));
    }
    let mut activity = Vec::new();
    if s.requests > 0 {
        activity.push(n("overview_replies", s.requests));
    }
    if s.calls > 0 {
        activity.push(n("count_call", s.calls));
    }
    if s.reasoning > 0 {
        activity.push(n("overview_reasoning", format_tokens(s.reasoning)));
    }
    let usage = if s.tokens() == 0 && s.total_cost == 0. {
        vec![
            Row::from(tr("overview_empty")),
            Row::styled(tr("overview_empty_action"), dim),
        ]
    } else {
        usage_table(s, width)
    };
    if !navigation.is_empty() {
        body.push(clip(navigation, width));
    }
    let title = clean(&s.title);
    let summary = joined(&summary, width);
    let compact = height < body.rows.len() + summary.len() + usage.len() + 9;
    if !title.is_empty() {
        body.push(heading(&title, width));
    }
    for line in summary {
        body.push(Row::styled(line, style("accent").bold()));
    }
    if !compact {
        for line in joined(&details, width) {
            body.push(Row::styled(line, dim));
        }
        body.push(Row::default());
        let label = format!("{} · {}", cap(&tr("metric_context")), s.model);
        body.push(heading(&label, width));
    }
    let prefix = if compact {
        format!(
            "{}  ",
            clip(&s.model, width.saturating_sub(visible_width(&size) + 4))
        )
    } else {
        String::new()
    };
    let meter_width = width.saturating_sub(visible_width(&prefix) + visible_width(&size) + 2);
    let mut meter = Row::from(prefix);
    if s.context_limit > 0 {
        meter.spans.extend(bar(ratio, meter_width, role).spans);
        meter.push_span("  ");
    }
    meter.push_span(Span::styled(size, style(role).bold()));
    body.push(meter);
    if !warning.is_empty() {
        body.push(Row::styled(clip(&warning, width), style(role)));
    }
    if !compact {
        for line in joined(&context, width) {
            body.push(Row::styled(line, dim));
        }
        body.push(Row::default());
        body.push(heading(&cap(&tr("metric_tokens")), width));
    }
    for line in usage {
        body.push(line);
    }
    if !compact {
        for line in joined(&activity, width) {
            body.push(Row::styled(line, dim));
        }
    }
    body.rows.truncate(height);
    body
}

fn breakdown(usage: &Usage) -> String {
    format!(
        "{}{}  {}{}  {}{}",
        symbol("symbols.input_tokens"),
        format_tokens(usage.input - usage.cache),
        symbol("symbols.cache_tokens"),
        format_tokens(usage.cache),
        symbol("symbols.output_tokens"),
        format_tokens(usage.output)
    )
}

fn roles(main: &Usage, workers: &Usage, width: usize) -> Vec<String> {
    let mut lines = Vec::new();
    for (key, usage) in [("metric_main", main), ("metric_subagents", workers)] {
        if usage.tokens() > 0 {
            let mut parts = vec![cap(&tr(key)), breakdown(usage)];
            if main.tokens() > 0 && workers.tokens() > 0 {
                parts.push(estimated_cost(usage.estimate()));
            }
            lines.extend(joined(&parts, width));
        }
    }
    lines
}

fn turn_details(turn: &Turn, width: usize) -> Vec<String> {
    let mut details = vec![
        clean(&turn.model),
        format_local(turn.ts, true).unwrap_or_default(),
        duration(turn.wall),
        n("turn_replies", turn.replies),
        n("count_call", turn.calls),
    ];
    if turn.reasoning > 0 {
        details.push(n("reasoning_tokens", format_tokens(turn.reasoning)));
    }
    let mut lines = joined(&details, width);
    lines.extend(roles(&turn.main(), &turn.workers, width));
    if turn.worker_requests > 0 {
        lines.extend(joined(
            &[
                cap(&tr("metric_subagents")),
                n("turn_replies", turn.worker_requests),
                n("count_call", turn.worker_calls),
            ],
            width,
        ));
    }
    lines
}

const SORT_KEYS: [&str; 4] = ["col_time", "col_cost", "metric_tokens", "col_duration"];

pub fn section_turns(s: &Snapshot, width: usize, selected: usize) -> Body {
    let mut body = Body::default();
    let Some(turn) = s.turns.get(selected.min(s.turns.len().saturating_sub(1))) else {
        body.head.push(tr("no_data"));
        return body;
    };
    body.selectable = true;
    let nw = s.turn_count().to_string().len();
    let mut tw = visible_width(&tr("metric_tokens"));
    let mut cw = visible_width(&tr("col_cost"));
    for turn in &s.turns {
        let total = turn.total();
        tw = tw.max(visible_width(&format_tokens(total.tokens())));
        cw = cw.max(visible_width(&estimated_cost(total.estimate())));
    }
    let mut pw = width.saturating_sub(nw + cw + 4);
    let tokens = pw >= tw + 2 + visible_width(&tr("col_prompt"));
    if tokens {
        pw -= tw + 2;
    }
    let time_width = visible_width("00-00 00:00");
    let time = pw >= time_width + 2 + visible_width(&tr("col_prompt")) * 2;
    if time {
        pw -= time_width + 2;
    }
    let line = |number: &str, date: &str, prompt: &str, amount: &str, cost: &str| {
        let mut row = Row::from(Span::styled(cell(number, nw, true), style("dim_text")));
        if time {
            row.push_span(Span::styled(
                format!("  {}", cell(date, time_width, false)),
                style("dim_text"),
            ));
        }
        row.push_span(format!("  {}", cell(prompt, pw, false)));
        if tokens {
            row.push_span(Span::styled(
                format!("  {}", cell(amount, tw, true)),
                style("dim_text"),
            ));
        }
        row.push_span(Span::styled(
            format!("  {}", cell(cost, cw, true)),
            style("accent"),
        ));
        row
    };
    body.head.push(
        line(
            "#",
            &tr("col_time"),
            &tr("col_prompt"),
            &tr("metric_tokens"),
            &tr("col_cost"),
        )
        .to_string(),
    );
    for item in &s.turns {
        let total = item.total();
        body.push(line(
            &item.num.to_string(),
            &format_local(item.ts, true).unwrap_or_default(),
            &clean(&item.prompt),
            &format_tokens(total.tokens()),
            &estimated_cost(total.estimate()),
        ));
    }
    body.foot = turn_details(turn, width);
    body
}

fn models_table(models: &[Model], total_cost: Option<f64>, selected: usize, width: usize) -> Body {
    let mut body = Body::default();
    let Some(model) = models.get(selected.min(models.len().saturating_sub(1))) else {
        body.head.push(tr("no_data"));
        return body;
    };
    body.selectable = true;
    let mut tw = visible_width(&tr("metric_tokens"));
    let mut cw = visible_width(&tr("col_cost"));
    for item in models {
        let usage = item.total();
        tw = tw.max(visible_width(&format_tokens(usage.tokens())));
        cw = cw.max(visible_width(&estimated_cost(usage.estimate())));
    }
    let share_width = visible_width(&tr("col_share")).max(visible_width("100%"));
    let mut name = width.saturating_sub(tw + cw + 4);
    let share = total_cost.is_some_and(|cost| cost > 0.)
        && name > share_width + 2 + visible_width(&tr("col_model")) * 2;
    let mut bar_width = 0;
    if share {
        name -= share_width + 2;
        if width > setting("table_width") {
            bar_width = (name / 3).min(setting("share_width"));
            if bar_width > 0 {
                name -= bar_width + 2;
            }
        }
    }
    let line = |label: &str, tokens: &str, cost: &str, ratio: Option<f64>| {
        let mut row = Row::from(cell(label, name, false));
        row.push_span(Span::styled(
            format!("  {}", cell(tokens, tw, true)),
            style("dim_text"),
        ));
        row.push_span(Span::styled(
            format!("  {}", cell(cost, cw, true)),
            style("accent"),
        ));
        if share {
            let pct = ratio.map_or_else(|| tr("col_share"), |r| format!("{:.0}%", r * 100.));
            row.push_span(format!("  {}", cell(&pct, share_width, true)));
            if bar_width > 0 {
                row.push_span("  ");
                if let Some(value) = ratio {
                    row.spans.extend(bar(value, bar_width, "accent").spans);
                }
            }
        }
        row
    };
    body.head.push(
        line(
            &tr("col_model"),
            &tr("metric_tokens"),
            &tr("col_cost"),
            None,
        )
        .to_string(),
    );
    for item in models {
        let usage = item.total();
        let ratio = total_cost
            .filter(|cost| *cost > 0.)
            .map(|cost| usage.cost / cost);
        body.push(line(
            &item.name,
            &format_tokens(usage.tokens()),
            &estimated_cost(usage.estimate()),
            ratio,
        ));
    }
    body.foot = roles(&model.main, &model.workers, width);
    body
}

fn history_body(history: &History, width: usize, selected: usize, period: Option<i64>) -> Body {
    let mut body = models_table(&history.models, history.total.cost, selected, width);
    let mut head = joined(
        &[
            period.map_or_else(|| tr("overall"), |p| n("last_n_days", p)),
            estimated_cost(history.total.cost),
            n("tokens_count", format_tokens(history.total.tokens)),
            n("count_session", history.sessions),
            n("count_turn", history.total.turns),
        ],
        width,
    );
    head.append(&mut body.head);
    body.head = head;
    body
}

pub fn section_history(
    width: usize,
    selected: usize,
    period: Option<i64>,
    stats: &JsonMap,
) -> Body {
    history_body(&History::from(stats), width, selected, period)
}

fn query_stats(
    query: &StatisticsQuery,
    period: Option<i64>,
    diagnostics: &dyn DiagnosticSink,
) -> Option<History> {
    match query(period) {
        Ok(data) => Some(History::from(&data)),
        Err(error) => {
            diagnostics.record("warning", "stats_query_failed", &error, &JsonMap::new());
            None
        }
    }
}

fn hints(section: usize) -> String {
    let mut pairs = vec![format!("←→ {}", tr("hint_section"))];
    if section > 0 {
        if section == 3 {
            pairs.push(format!("p {}", tr("hint_period")));
            pairs.push(format!("g {}", tr("hint_graph")));
        } else if section == 1 {
            pairs.push(format!("s {}", tr("hint_sort")));
        }
        pairs.push(format!("↑↓ {}", tr("hint_row")));
        pairs.push(format!("enter {}", tr("hint_details")));
    }
    pairs.push(format!("esc {}", tr("hint_close")));
    pairs.join(&symbol("symbols.separator"))
}

pub struct StatsOverlay {
    pub snap: Snapshot,
    pub period: Option<i64>,
    pub section: usize,
    pub sel: [Cell<usize>; 4],
    pub diagnostics: Arc<dyn DiagnosticSink>,
    settings: Arc<dyn SettingsPort>,
    query: StatisticsQuery,
    stats_cache: RefCell<HashMap<Option<i64>, Option<Arc<History>>>>,
    periods: Vec<Option<i64>>,
    page: Cell<usize>,
    budget: Cell<usize>,
    hints: [String; 4],
    back_hint: String,
    sort: usize,
    graph: usize,
    detail: bool,
    offset: Cell<usize>,
    response: Option<oneshot::Sender<()>>,
    finished: bool,
}

impl StatsOverlay {
    pub fn new(
        snap: Snapshot,
        period: Option<i64>,
        query: StatisticsQuery,
        diagnostics: Arc<dyn DiagnosticSink>,
        settings: Arc<dyn SettingsPort>,
    ) -> Self {
        let mut periods = PERIODS.to_vec();
        if !periods.contains(&period) {
            periods.push(period);
        }
        let (hints, back_hint, budget) = use_ui_settings(settings.clone(), || {
            (
                std::array::from_fn(hints),
                format!("↑↓ {} · esc {}", tr("hint_scroll"), tr("hint_back")),
                setting("height"),
            )
        });
        Self {
            snap,
            period: period.or(Some(7)),
            section: if period.is_some() { 3 } else { 0 },
            sel: Default::default(),
            diagnostics,
            settings,
            query,
            stats_cache: Default::default(),
            periods,
            page: Cell::new(1),
            budget: Cell::new(budget),
            hints,
            back_hint,
            sort: 0,
            graph: 0,
            detail: false,
            offset: Cell::new(0),
            response: None,
            finished: false,
        }
    }

    pub fn attach_result(&mut self) -> oneshot::Receiver<()> {
        let (sender, receiver) = oneshot::channel();
        self.response = Some(sender);
        receiver
    }

    fn stats(&self) -> Option<Arc<History>> {
        self.stats_cache
            .borrow_mut()
            .entry(self.period)
            .or_insert_with(|| {
                query_stats(&self.query, self.period, self.diagnostics.as_ref()).map(Arc::new)
            })
            .clone()
    }

    fn tabs(&self, width: usize) -> Row {
        let labels = SECTIONS.map(|name| tr(&format!("tab_{name}")));
        let size = labels.iter().map(|s| visible_width(s)).sum::<usize>();
        let gap = (width.saturating_sub(size) / labels.len()).min(setting("tab_gap"));
        let mut row = Row::default();
        for (i, label) in labels.into_iter().enumerate() {
            let paint = if i == self.section {
                select().patch(style("accent")).bold()
            } else {
                style("dim_text")
            };
            if i > 0 {
                row.push_span(" ".repeat(gap.max(1)));
            }
            row.push_span(Span::styled(label, paint));
        }
        row
    }

    pub fn render_frame(&self, width: usize) -> Vec<Row> {
        use_ui_settings(self.settings.clone(), || {
            let height = self.budget.get();
            if height == 0 || width == 0 {
                return vec![];
            }
            if height < 5 {
                return vec![Row::from(clip(&tr("min_height"), width))];
            }
            let min = setting("min_width").max(visible_width(&tr("overview_empty_action")));
            if width < min {
                return vec![Row::from(clip(&n("overview_min_width", min), width))];
            }
            let margin = setting("gutter").min((width - min) / 2);
            let content = width - 2 * margin;
            let mut rows = vec![heading(&tr("title"), content), self.tabs(content)];
            let budget = height - rows.len();
            if self.section == 0 {
                let session = section_session(&self.snap, content, "", Some(budget));
                rows.extend(session.rows.into_iter().map(|(_, row)| row));
            } else {
                rows.extend(self.list(content, budget));
            }
            for row in &mut rows {
                if row.width() > content {
                    *row = Row::from(clip(&row.to_string(), content));
                }
                row.spans.insert(0, Span::raw(" ".repeat(margin)));
            }
            rows.truncate(height);
            rows
        })
    }

    pub fn plain(&self, width: usize) -> String {
        self.render_frame(width)
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
            .join("\n")
    }

    fn list(&self, width: usize, budget: usize) -> Vec<Row> {
        let cursor = &self.sel[self.section];
        let pos = cursor.get();
        let mut history = None;
        let mut body = match self.section {
            1 => {
                let mut body = section_turns(&self.snap, width, pos);
                body.head.insert(
                    0,
                    format!("{} · {}", tr(SORT_KEYS[self.sort]), self.snap.title),
                );
                body
            }
            2 => {
                let mut body = models_table(&self.snap.models, self.snap.estimate(), pos, width);
                body.head.insert(0, self.snap.title.clone());
                body
            }
            _ => {
                let Some(report) = self.stats() else {
                    return vec![Row::styled(tr("query_failed"), style("error"))];
                };
                let body = history_body(&report, width, pos, self.period);
                history = Some(report);
                body
            }
        };
        let total = body.rows.len();
        let selected = pos.min(total.saturating_sub(1));
        cursor.set(selected);
        let mut rows = Vec::new();
        if self.detail && total > 0 {
            let (title, usage) = if self.section == 1 {
                let turn = &self.snap.turns[selected];
                (format!("#{}  {}", turn.num, turn.prompt), turn.total())
            } else {
                let items = history.as_ref().map_or(&self.snap.models, |h| &h.models);
                let model = &items[selected];
                (model.name.clone(), model.total())
            };
            rows.push(heading(
                &format!(
                    "{} · {}",
                    estimated_cost(usage.estimate()),
                    n("tokens_count", format_tokens(usage.tokens()))
                ),
                width,
            ));
            rows.extend(body.foot.into_iter().map(Row::from));
            rows.push(Row::default());
            rows.extend(wrap_visible(&title, width).into_iter().map(Row::from));
            let start = self.offset.get().min(rows.len().saturating_sub(budget));
            self.offset.set(start);
            self.page.set(budget);
            return rows.into_iter().skip(start).take(budget).collect();
        }
        let columns = body.head.pop().unwrap_or_default();
        for (index, line) in body.head.into_iter().enumerate() {
            if rows.len() + 2 >= budget {
                break;
            }
            if index == 0 {
                let position = if total > 0 {
                    format!("  {}/{total}", selected + 1)
                } else {
                    String::new()
                };
                let left = width.saturating_sub(visible_width(&position));
                if visible_width(&line) <= left || self.section != 3 {
                    rows.push(Row::styled(
                        cell(&line, left, false) + &position,
                        style("accent").bold(),
                    ));
                    continue;
                }
            }
            rows.push(Row::from(line));
        }
        if let (Some(report), Some(days)) = (history.as_ref(), self.period) {
            let room = budget.saturating_sub(rows.len() + 3);
            rows.extend(chart::draw(report, days, self.graph, width, room));
        }
        rows.push(Row::styled(columns, style("dim_text").bold()));
        let mut room = budget.saturating_sub(rows.len());
        if room < body.foot.len() + 1 + total.min(3) {
            body.foot.clear();
        }
        if !body.foot.is_empty() {
            room -= body.foot.len() + 1;
        }
        self.page.set(room.max(1));
        let start = selected
            .saturating_sub(room / 2)
            .min(total.saturating_sub(room));
        for (i, (plain, styled)) in body.rows.into_iter().enumerate().skip(start).take(room) {
            if i == selected {
                rows.push(Row::styled(cell(&plain, width, false), select().bold()));
            } else {
                rows.push(styled);
            }
        }
        if !body.foot.is_empty() {
            rows.push(Row::styled("─".repeat(width), style("dim_text")));
            rows.extend(body.foot.into_iter().map(Row::from));
        }
        rows
    }

    fn sort_turns(&mut self) {
        let cursor = &self.sel[1];
        let turns = &mut self.snap.turns;
        let selected = turns.get(cursor.get()).map(|turn| turn.num);
        self.sort = (self.sort + 1) % SORT_KEYS.len();
        turns.sort_by(|a, b| {
            let order = match self.sort {
                1 => b
                    .total()
                    .estimate()
                    .partial_cmp(&a.total().estimate())
                    .unwrap_or(std::cmp::Ordering::Equal),
                2 => b.total().tokens().cmp(&a.total().tokens()),
                3 => b.wall.total_cmp(&a.wall),
                _ => a.num.cmp(&b.num),
            };
            order.then_with(|| a.num.cmp(&b.num))
        });
        cursor.set(
            turns
                .iter()
                .position(|t| Some(t.num) == selected)
                .unwrap_or_default(),
        );
    }
}

impl Overlay for StatsOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }

    fn fills_available_height(&self) -> bool {
        true
    }

    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_frame(width as usize)))
    }

    fn set_viewport(&self, rows: usize, _cursor: usize) {
        self.budget.set(rows);
    }

    fn hint(&self) -> &str {
        if self.detail {
            &self.back_hint
        } else {
            &self.hints[self.section]
        }
    }

    fn version(&self) -> Option<Value> {
        Some(json!([
            self.section,
            self.sel[self.section].get(),
            self.period,
            self.sort,
            self.graph,
            self.detail,
            self.offset.get()
        ]))
    }

    fn is_finished(&self) -> bool {
        self.finished
    }

    fn handle_key(&mut self, key: &str, _event: Option<&Event>) -> bool {
        let cursor = if self.detail {
            &self.offset
        } else {
            &self.sel[self.section]
        };
        let move_by = |delta| cursor.set(cursor.get().saturating_add_signed(delta));
        match key {
            "escape" | "enter" if self.detail => self.detail = false,
            "escape" | "c-c" | "q" | "Q" => {
                self.finished = true;
                if let Some(tx) = self.response.take() {
                    let _ = tx.send(());
                }
            }
            "up" | "k" => move_by(-1),
            "down" | "j" => move_by(1),
            "pageup" => move_by(-(self.page.get() as isize)),
            "pagedown" => move_by(self.page.get() as isize),
            "home" => cursor.set(0),
            "end" => cursor.set(usize::MAX),
            _ if self.detail => {}
            "left" | "h" => self.section = (self.section + SECTIONS.len() - 1) % SECTIONS.len(),
            "right" | "l" | "tab" => self.section = (self.section + 1) % SECTIONS.len(),
            "1" | "2" | "3" | "4" => self.section = (key.as_bytes()[0] - b'1') as usize,
            "enter" if self.section > 0 => {
                self.offset.set(0);
                self.detail = match self.section {
                    1 => !self.snap.turns.is_empty(),
                    2 => !self.snap.models.is_empty(),
                    _ => self.stats().is_some_and(|report| !report.models.is_empty()),
                };
            }
            "s" | "S" if self.section == 1 => self.sort_turns(),
            "g" | "G" if self.section == 3 => self.graph = (self.graph + 1) % 6,
            "p" | "P" if self.section == 3 => {
                let index = self
                    .periods
                    .iter()
                    .position(|value| *value == self.period)
                    .unwrap_or_default();
                self.period = self.periods[(index + 1) % self.periods.len()];
                self.sel[3].set(0);
            }
            _ => {}
        }
        true
    }
}

pub fn static_summary(
    snap: &Snapshot,
    period: Option<i64>,
    query: &StatisticsQuery,
    diagnostics: &dyn DiagnosticSink,
) -> String {
    let width = setting("static_width").max(visible_width(&tr("overview_empty_action")));
    let stats = query_stats(query, period, diagnostics);
    let mut out = vec![];
    if period.is_none() {
        out.push(section_session(snap, width, "", None).plain());
        out.push(String::new());
    }
    let Some(report) = stats else {
        out.push(tr("query_failed"));
        return out.join("\n");
    };
    let history = history_body(&report, width, 0, period);
    out.extend(history.head);
    out.extend(history.rows.into_iter().map(|(plain, _)| plain));
    out.join("\n")
}

#[allow(clippy::too_many_arguments)]
pub async fn stats_interactive(
    session: SharedSession,
    period: Option<i64>,
    active_model: &str,
    sessions: Arc<FrontendSessionService>,
    catalog: Arc<dyn ModelStatisticsCatalog>,
    diagnostics: Arc<dyn DiagnosticSink>,
    shell: Option<&UnboundedSender<ShellUpdate>>,
    settings: Arc<dyn SettingsPort>,
    ui: &dyn CommandUi,
) -> Result<(), String> {
    let snap = collect(&session.lock(), active_model, catalog.as_ref())?;
    let query: StatisticsQuery = Arc::new(move |days| sessions.get_statistics(days));
    let Some(shell) = shell else {
        ui.notice(use_ui_settings(settings, || {
            static_summary(&snap, period, &query, diagnostics.as_ref())
        }));
        return Ok(());
    };
    let mut overlay = StatsOverlay::new(snap, period, query, diagnostics, settings);
    let receiver = overlay.attach_result();
    shell
        .send(ShellUpdate::Stats(Box::new(overlay)))
        .map_err(|_| "Terminal shell unavailable".to_owned())?;
    receiver
        .await
        .map_err(|_| "Statistics overlay closed".to_owned())
}
