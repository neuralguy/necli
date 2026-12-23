//! Terminal statistics for a session, its user turns and persisted model history.
use super::super::definitions::contracts::CommandUi;
use crate::{
    application::{
        frontend::session_service::FrontendSessionService,
        sessions::{
            service::SharedSession,
            session::{Message, Session},
        },
    },
    core::{
        models::{
            constants::DEFAULT_CONTEXT_LIMIT,
            primitives::JsonMap,
            usage::{cache_cost_params, input_cost_with_cache, int_value},
        },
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
            formatting::format_tokens,
            overlay::{Overlay, OverlayProperties},
            overlays::scroll_window,
            rendering::Renderable,
            shell::ShellUpdate,
            text_layout::{clip_visible, visible_width},
        },
        shared::{formatting::format_cost as money, time::format_local},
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
    hash::{DefaultHasher, Hash, Hasher},
    sync::Arc,
};
use tokio::sync::{mpsc::UnboundedSender, oneshot};
use unicode_casefold::UnicodeCaseFold;
pub const SECTIONS: [&str; 3] = ["session", "turns", "history"];

fn tr(key: &str) -> String {
    t(&format!("stats.{key}"), &JsonMap::new()).unwrap_or_else(|_| key.into())
}
fn translated(key: &str, args: Value) -> String {
    t(&format!("stats.{key}"), args.as_object().unwrap()).unwrap_or_else(|_| key.into())
}
fn n(key: &str, value: impl Into<Value>) -> String {
    let value: Value = value.into();
    translated(key, json!({"n":value}))
}
fn count(value: i64, noun: &str) -> String {
    n(&format!("count_{noun}"), value)
}
fn symbol(key: &str, default: &str) -> String {
    current_ui_settings()
        .get(key, Value::Null)
        .as_str()
        .unwrap_or(default)
        .to_string()
}
fn color(role: &str) -> Option<Color> {
    let s = symbol(&format!("colors.{role}"), "");
    if s.is_empty() || s == "default" {
        return None;
    }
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
fn clean(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .replace('\x1b', "␛")
}
fn cap(text: &str) -> String {
    let mut chars = text.chars();
    match chars.next() {
        Some(c) => c.to_uppercase().collect::<String>() + &chars.as_str().to_lowercase(),
        None => String::new(),
    }
}
fn clip(text: &str, width: usize) -> String {
    clip_visible(text, width, "…")
}
pub fn cell(text: &str, width: usize, right: bool) -> String {
    let text = clip(text, width);
    let blanks = " ".repeat(width.saturating_sub(visible_width(&text)));
    if right {
        blanks + &text
    } else {
        text + &blanks
    }
}
pub fn bar_plain(ratio: f64, width: usize) -> String {
    let ratio = ratio.clamp(0., 1.);
    let filled = ((width as f64 * ratio).round_ties_even() as usize)
        .max(usize::from(ratio > 0.))
        .min(width);
    symbol("menu_icons.bar_filled", "█").repeat(filled)
        + &symbol("menu_icons.bar_empty", "░").repeat(width - filled)
}
fn estimated_money(cost: f64, unpriced: bool) -> String {
    if unpriced {
        "—".into()
    } else {
        money(cost)
    }
}
fn duration(seconds: f64) -> String {
    format_duration(seconds, true, true)
}
fn number(m: &JsonMap, key: &str) -> i64 {
    m.get(key).and_then(int_value).unwrap_or(0)
}
fn amount(m: &JsonMap, key: &str) -> f64 {
    m.get(key)
        .and_then(|v| v.as_f64().or_else(|| v.as_str()?.parse().ok()))
        .unwrap_or(0.)
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Turn {
    pub num: usize,
    pub ts: f64,
    pub prompt: String,
    pub model: String,
    pub prompt_tokens: i64,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub reasoning: i64,
    pub cache_read: i64,
    pub cost: f64,
    pub wall: f64,
    pub replies: i64,
}
#[derive(Clone, Debug, PartialEq)]
pub struct Snapshot {
    pub title: String,
    pub model: String,
    pub context_used: i64,
    pub context_limit: i64,
    pub billed_input: i64,
    pub output: i64,
    pub reasoning: i64,
    pub cache_read: i64,
    pub total_cost: f64,
    pub subagent_cost: f64,
    pub subagent_input: i64,
    pub subagent_output: i64,
    pub subagent_cache_read: i64,
    pub elapsed: f64,
    pub compression_count: usize,
    pub turns: Vec<Turn>,
}
impl Default for Snapshot {
    fn default() -> Self {
        Self {
            title: String::new(),
            model: String::new(),
            context_used: 0,
            context_limit: DEFAULT_CONTEXT_LIMIT,
            billed_input: 0,
            output: 0,
            reasoning: 0,
            cache_read: 0,
            total_cost: 0.,
            subagent_cost: 0.,
            subagent_input: 0,
            subagent_output: 0,
            subagent_cache_read: 0,
            elapsed: 0.,
            compression_count: 0,
            turns: vec![],
        }
    }
}
fn usage_int(message: &Message, key: &str) -> i64 {
    message.usage.as_ref().map_or(0, |m| number(m, key))
}
pub fn msg_cost(
    message: &Message,
    model: &str,
    input: i64,
    output: i64,
    usage: Option<&JsonMap>,
    catalog: &dyn ModelStatisticsCatalog,
    prices: &mut HashMap<String, (f64, f64)>,
) -> f64 {
    estimated_message_cost(message, model, input, output, usage, |name| {
        Some(
            *prices
                .entry(name.into())
                .or_insert_with(|| catalog.get_pricing(name)),
        )
    })
    .unwrap_or_default()
}

fn estimated_message_cost(
    message: &Message,
    model: &str,
    input: i64,
    output: i64,
    usage: Option<&JsonMap>,
    legacy: impl FnOnce(&str) -> Option<(f64, f64)>,
) -> Option<f64> {
    use crate::application::sessions::accounting::read_price_quote;
    if input == 0 && output == 0 {
        return Some(0.0);
    }
    let name = if model.is_empty() { "unknown" } else { model };
    let (price_in, price_out) = read_price_quote(usage).unwrap_or_else(|| legacy(name))?;
    let mut params = cache_cost_params(usage);
    params.cache_creation_tokens = usage_int(message, "cache_creation");
    params.cache_read_tokens = usage_int(message, "cache_read");
    Some(input_cost_with_cache(input, price_in, params) + output as f64 * price_out / 1_000_000.)
}
pub fn collect_turns(
    session: &Session,
    catalog: &dyn ModelStatisticsCatalog,
) -> Result<Vec<Turn>, String> {
    collect_turn_costs(session, catalog).map(|(turns, _)| turns)
}

fn collect_turn_costs(
    session: &Session,
    catalog: &dyn ModelStatisticsCatalog,
) -> Result<(Vec<Turn>, Vec<bool>), String> {
    let mut turns = Vec::new();
    let mut usage = session.assistant_usage()?.into_iter();
    let mut prices: HashMap<String, Option<(f64, f64)>> = HashMap::new();
    for msg in &session.messages {
        if msg.role == "user" && !msg.synthetic {
            turns.push((
                Turn {
                    num: turns.len() + 1,
                    ts: msg.timestamp,
                    prompt: clean(&msg.content()?),
                    ..Default::default()
                },
                false,
            ));
            continue;
        }
        if msg.role != "assistant" {
            continue;
        }
        let (model, input, output, usage) = usage.next().ok_or("Missing assistant usage")?;
        let Some((turn, unpriced)) = turns.last_mut() else {
            continue;
        };
        let estimate = estimated_message_cost(msg, &model, input, output, usage.as_ref(), |name| {
            *prices
                .entry(name.into())
                .or_insert_with(|| catalog.known_pricing(name))
        });
        if let Some(cost) = estimate {
            turn.cost += cost;
        } else {
            *unpriced = true;
        }
        turn.replies += 1;
        turn.input_tokens += input;
        turn.output_tokens += output;
        turn.prompt_tokens = turn.prompt_tokens.max(input);
        turn.reasoning += usage_int(msg, "reasoning");
        turn.cache_read += usage_int(msg, "cache_read");
        if !model.is_empty() {
            turn.model = model;
        }
        turn.wall = (msg.timestamp - turn.ts).max(0.);
    }
    Ok(turns.into_iter().unzip())
}

#[derive(Default)]
struct PriceCoverage {
    main_unpriced: bool,
    turn_unpriced: Vec<bool>,
}

pub fn collect(
    session: &Session,
    active_model: &str,
    catalog: &dyn ModelStatisticsCatalog,
) -> Result<Snapshot, String> {
    collect_priced(session, active_model, catalog).map(|(snapshot, _)| snapshot)
}

fn collect_priced(
    session: &Session,
    active_model: &str,
    catalog: &dyn ModelStatisticsCatalog,
) -> Result<(Snapshot, PriceCoverage), String> {
    let model = if active_model.is_empty() {
        session.last_model()
    } else {
        active_model
    };
    let (turns, turn_unpriced) = collect_turn_costs(session, catalog)?;
    let coverage = PriceCoverage {
        main_unpriced: session.agent_cost_estimate()?.is_none(),
        turn_unpriced,
    };
    let snapshot = Snapshot {
        title: if session.title.is_empty() {
            session.id.clone()
        } else {
            session.title.clone()
        },
        model: model.to_owned(),
        context_used: session.context_tokens()?,
        context_limit: catalog.get_context_limit(model),
        total_cost: session.total_cost()?,
        subagent_cost: session.subagent_cost(),
        billed_input: session.input_tokens()?,
        output: session.output_tokens(),
        subagent_input: session.subagent_input_tokens,
        subagent_output: session.subagent_output_tokens,
        subagent_cache_read: session.subagent_cache_read_tokens,
        reasoning: turns.iter().map(|turn| turn.reasoning).sum(),
        cache_read: session.cache_read_tokens(),
        elapsed: (session.updated_at - session.created_at).max(0.),
        compression_count: session.compressions.len(),
        turns,
    };
    Ok((snapshot, coverage))
}
type Row = Line<'static>;
#[derive(Debug)]
pub struct Body {
    pub head: Vec<String>,
    pub rows: Vec<(String, Row)>,
    pub foot: Vec<String>,
    pub selectable: bool,
}
impl Default for Body {
    fn default() -> Self {
        Self {
            head: vec![],
            rows: vec![],
            foot: vec![],
            selectable: true,
        }
    }
}
impl Body {
    fn single(text: String) -> Self {
        Self {
            rows: vec![(text.clone(), Row::from(text))],
            selectable: false,
            ..Default::default()
        }
    }
    pub fn plain(&self) -> String {
        self.rows
            .iter()
            .map(|(s, _)| s.as_str())
            .collect::<Vec<_>>()
            .join("\n")
    }
}
pub fn overview_wrap(parts: &[String], width: usize) -> Vec<String> {
    let mut lines = vec![];
    let mut current = String::new();
    for part in parts {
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
fn widths(rows: &[Vec<String>]) -> Vec<usize> {
    (0..rows[0].len())
        .map(|i| {
            rows.iter()
                .map(|row| visible_width(&row[i]))
                .max()
                .unwrap_or(0)
        })
        .collect()
}
fn row_width(widths: &[usize]) -> usize {
    widths.iter().sum::<usize>() + 2 * (widths.len() - 1)
}
pub fn overview_usage(s: &Snapshot, width: usize) -> Vec<String> {
    overview_usage_priced(s, width, false)
}

fn overview_usage_priced(s: &Snapshot, width: usize, unpriced_main: bool) -> Vec<String> {
    let aux = s.subagent_cost != 0.
        || s.subagent_input != 0
        || s.subagent_output != 0
        || s.subagent_cache_read != 0;
    let mut header = vec![
        tr("overview_agent"),
        tr("overview_input"),
        tr("overview_cache"),
        tr("col_output"),
    ];
    let mut values = vec![vec![
        cap(&tr("metric_main")),
        format_tokens(s.billed_input - s.cache_read),
        format_tokens(s.cache_read),
        format_tokens(s.output),
    ]];
    if aux {
        header.insert(1, tr("col_cost"));
        values[0].insert(
            1,
            estimated_money(s.total_cost - s.subagent_cost, unpriced_main),
        );
        values.push(vec![
            cap(&tr("metric_subagents")),
            money(s.subagent_cost),
            format_tokens(s.subagent_input - s.subagent_cache_read),
            format_tokens(s.subagent_cache_read),
            format_tokens(s.subagent_output),
        ]);
    }
    let mut rows = vec![header.clone()];
    rows.extend(values.clone());
    let mut columns = widths(&rows);
    if width < 60 || row_width(&columns) > width {
        rows = vec![vec![String::new(), tr("overview_main_short")]];
        if aux {
            rows[0].push(cap(&tr("metric_subagents")));
        }
        for (i, label) in header.into_iter().enumerate().skip(1) {
            let mut row = vec![label];
            row.extend(values.iter().map(|v| v[i].clone()));
            rows.push(row);
        }
        columns = widths(&rows);
    }
    let total = row_width(&columns);
    let count = columns.len();
    if total > width {
        columns[0] = columns[0].saturating_sub(total - width).max(1);
    } else {
        let numeric = columns[1..].iter().copied().max().unwrap();
        let grid = columns[0] + (numeric + 2) * (count - 1);
        if grid <= width {
            columns[0] += width - grid;
            columns[1..].fill(numeric);
        } else {
            for (i, col) in columns.iter_mut().enumerate() {
                *col += (width - total) / count + usize::from(i < (width - total) % count);
            }
        }
    }
    rows.into_iter()
        .map(|row| {
            row.iter()
                .zip(&columns)
                .enumerate()
                .map(|(i, (value, w))| cell(value, *w, i > 0))
                .collect::<Vec<_>>()
                .join("  ")
        })
        .collect()
}
fn heading(title: &str, width: usize) -> String {
    let text = clip(&format!("─ {title} "), width);
    let remaining = width.saturating_sub(visible_width(&text));
    text + &"─".repeat(remaining)
}
fn navigation_line(navigation: &str, metadata: &str, inner: usize) -> String {
    let title_width = inner.saturating_sub(visible_width(navigation) + 4);
    let nav = if title_width > 4 {
        cell(navigation, inner - title_width - 2, false) + &cell(metadata, title_width, true)
    } else {
        navigation.into()
    };
    format!("  │{}│", cell(&nav, inner, false))
}
fn paint_line(text: String, role: &str, metrics: &[(String, Style)]) -> Row {
    // Rich paints whole runs (not just the first '$' or the box-drawing
    // characters). Keep the existing plain row for measuring the frame, then
    // assign styles using the actual localized metric text.
    let secondary = style("dim_text");
    let border = text.trim_start().starts_with(['╭', '├', '╰']);
    let mut ranges = Vec::new();
    if !border {
        for (metric, style) in metrics {
            if !metric.is_empty() {
                if let Some(i) = text.find(metric) {
                    ranges.push((i..i + metric.len(), *style));
                }
            }
        }
    }
    let bar = style(role);
    let filled = symbol("menu_icons.bar_filled", "█");
    let blank = symbol("menu_icons.bar_empty", "░");
    let mut row = Row::default();
    let mut run = String::new();
    let mut active = Style::default();
    for (offset, c) in text.char_indices() {
        let paint = if border || "╭╮╰╯├┤┬┴─│·".contains(c) || blank.contains(c)
        {
            secondary
        } else if filled.contains(c) {
            bar
        } else if let Some((_, style)) = ranges.iter().find(|(range, _)| range.contains(&offset)) {
            *style
        } else {
            Style::default()
        };
        if active != paint && !run.is_empty() {
            row.push_span(Span::styled(std::mem::take(&mut run), active));
        }
        active = paint;
        run.push(c);
    }
    if !run.is_empty() {
        row.push_span(Span::styled(run, active));
    }
    row
}
fn indent(lines: Vec<String>) -> Vec<String> {
    lines.into_iter().map(|s| format!("  {s}")).collect()
}
pub fn section_session(
    s: &Snapshot,
    width: usize,
    navigation: &str,
    budget: Option<usize>,
) -> Body {
    section_session_priced(s, width, navigation, budget, false)
}

fn section_session_priced(
    s: &Snapshot,
    width: usize,
    navigation: &str,
    budget: Option<usize>,
    unpriced_main: bool,
) -> Body {
    if width < 44 {
        return Body::single(clip(
            &n("overview_min_width", 44),
            width.saturating_sub(1).max(1),
        ));
    }
    let inner = (width - 6).min(88);
    let available = inner - 4;
    let input = s.billed_input + s.subagent_input;
    let total = input + s.output + s.subagent_output;
    let turns = s.turns.len() as i64;
    let summary = [
        estimated_money(s.total_cost, unpriced_main),
        n("tokens_count", format_tokens(total)),
        count(turns, "turn"),
        translated("overview_elapsed", json!({"duration":duration(s.elapsed)})),
    ];
    let average = if turns > 0 {
        translated(
            "overview_cost_turn",
            json!({"cost":estimated_money(s.total_cost/turns as f64, unpriced_main)}),
        )
    } else {
        String::new()
    };
    let (ratio, percent, size, free) = if s.context_limit != 0 {
        let ratio = s.context_used as f64 / s.context_limit as f64;
        (
            ratio,
            format!("{:.0}%", ratio * 100.),
            format!(
                "{} / {}",
                format_tokens(s.context_used),
                format_tokens(s.context_limit)
            ),
            format_tokens((s.context_limit - s.context_used).max(0)),
        )
    } else {
        (0., "—".into(), "—".into(), "—".into())
    };
    let (role, warning) = if ratio >= 1. {
        ("error", tr("overview_context_full"))
    } else if ratio >= 0.85 {
        ("warning", tr("overview_context_low"))
    } else {
        ("bar_filled", String::new())
    };
    let mut context_title = cap(&tr("metric_context"));
    if !s.model.is_empty() {
        context_title.push_str(&format!(" · {}", clean(&s.model)));
    }
    let free = n("overview_context_free", free);
    let compressions = n("overview_compressions", s.compression_count);
    let mut details = vec![];
    if input != 0 {
        details.push(translated("overview_cache_share",json!({"pct":format!("{:.1}",(s.cache_read+s.subagent_cache_read) as f64/input as f64*100.)})));
    }
    let replies = s.turns.iter().map(|t| t.replies).sum::<i64>();
    if replies != 0 {
        details.push(n("overview_replies", replies));
    }
    if s.reasoning != 0 {
        details.push(n("overview_reasoning", format_tokens(s.reasoning)));
    }
    let usage = if total == 0 && s.total_cost == 0. {
        vec![tr("overview_empty"), tr("overview_empty_action")]
    } else {
        overview_usage_priced(s, available, unpriced_main)
    };
    let secondary = style("dim_text");
    let mut metrics = vec![
        (summary[0].clone(), style("accent").bold()),
        (summary[1].clone(), Style::default().bold()),
        (average.clone(), secondary),
        (warning.clone(), style(role)),
    ];
    if total != 0 || s.total_cost != 0.0 {
        if let Some(header) = usage.first() {
            metrics.push((header.clone(), secondary));
        }
    }
    let compact_start = metrics.len();
    if inner >= 70 {
        metrics.push((format!("{free} · {compressions}"), secondary));
    } else {
        metrics.push((clip(&context_title, available), secondary));
    }
    metrics.extend(details.iter().cloned().map(|text| (text, secondary)));
    let mut framed = vec![format!("  ╭{}╮", heading(&tr("title"), inner))];
    if !navigation.is_empty() {
        framed.push(navigation_line(navigation, &clean(&s.title), inner));
    }
    let mut lines = vec![];
    if inner >= 70 {
        let left = (inner - 4) / 2;
        let right = inner - left - 1;
        let col = (left - 4) / 2;
        let a = [
            format!(
                "  {}{}",
                cell(&summary[0], col, false),
                cell(&summary[1], left - col - 2, false)
            ),
            format!(
                "  {}{}",
                cell(&summary[2], col, false),
                cell(&summary[3], left - col - 2, false)
            ),
            format!("  {average}"),
        ];
        let b = [
            format!("  {}  {percent}", bar_plain(ratio, right - 12)),
            format!("  {size}"),
            format!("  {free} · {compressions}"),
        ];
        lines.push(format!(
            "├{}┬{}┤",
            heading(&tr("overview_session"), left),
            heading(&context_title, right)
        ));
        for (a, b) in a.into_iter().zip(b) {
            lines.push(format!(
                "│{}│{}│",
                cell(&a, left, false),
                cell(&b, right, false)
            ));
        }
        lines.push(format!("├{}┴{}┤", "─".repeat(left), "─".repeat(right)));
    } else {
        lines.extend(indent(overview_wrap(&summary, available)));
        if !average.is_empty() {
            lines.push(format!("  {average}"));
        }
        lines.push(String::new());
        lines.push(format!("  {}", clip(&context_title, available)));
        lines.push(format!("  {}  {percent}", bar_plain(ratio, available - 7)));
        lines.extend(indent(overview_wrap(
            &[size.clone(), free, compressions.clone()],
            available,
        )));
        lines.push(format!("├{}┤", "─".repeat(inner)));
    }
    lines.extend(indent(usage.clone()));
    if !warning.is_empty() {
        lines.push(format!("  {warning}"));
    }
    if !details.is_empty() {
        lines.push(String::new());
        lines.extend(indent(overview_wrap(&details, available)));
    }
    let reserved = framed.len() + 1;
    if let Some(budget) = budget.filter(|b| lines.len() + reserved > *b) {
        metrics.truncate(compact_start);
        lines = indent(overview_wrap(&summary, available));
        let mut context = vec![
            clip(&context_title, (available - 12).max(4)),
            format!("{} {percent}", bar_plain(ratio, (available / 3).min(16))),
            size,
        ];
        if !warning.is_empty() {
            context.push(warning);
        }
        lines.extend(indent(overview_wrap(&context, available)));
        lines.extend(indent(usage));
        let mut compact = vec![compressions];
        if let Some(first) = details.first() {
            compact.insert(0, first.clone());
        }
        if !average.is_empty() {
            compact.push(average);
        }
        let footer = overview_wrap(&compact, available);
        if lines.len() + footer.len() + reserved <= budget {
            metrics.extend(footer.iter().cloned().map(|text| (text, secondary)));
            lines.extend(indent(footer));
        }
        if lines.len() + reserved > budget {
            return Body::single(clip(&tr("overview_min_height"), width - 1));
        }
    }
    for line in lines {
        if line.starts_with(['├', '│']) {
            framed.push(format!("  {line}"));
        } else {
            framed.push(format!("  │{}│", cell(&line, inner, false)));
        }
    }
    framed.push(format!("  ╰{}╯", "─".repeat(inner)));
    Body {
        rows: framed
            .into_iter()
            .map(|line| (line.clone(), paint_line(line, role, &metrics)))
            .collect(),
        selectable: false,
        ..Default::default()
    }
}
fn display(text: &str) -> String {
    let text = clean(text);
    if text.is_empty() {
        "—".into()
    } else {
        text
    }
}
pub fn section_turns(s: &Snapshot, width: usize, selected: usize) -> Body {
    section_turns_priced(s, width, selected, &[])
}

fn section_turns_priced(s: &Snapshot, width: usize, selected: usize, unpriced: &[bool]) -> Body {
    let unpriced_at = |index: usize| unpriced.get(index).copied().unwrap_or_default();
    let mut body = Body::default();
    let Some(last) = s.turns.last() else {
        body.selectable = false;
        body.head.push(tr("no_data"));
        return body;
    };
    let tokens = |turn: &Turn| format_tokens(turn.input_tokens + turn.output_tokens);
    let token_total = s
        .turns
        .iter()
        .map(|t| t.input_tokens + t.output_tokens)
        .sum();
    body.head = overview_wrap(
        &[
            cap(&tr("metric_main")),
            estimated_money(
                s.turns.iter().map(|t| t.cost).sum(),
                unpriced.iter().any(|unpriced| *unpriced),
            ),
            n("tokens_count", format_tokens(token_total)),
            count(s.turns.len() as i64, "turn"),
        ],
        width,
    );
    body.head.push(String::new());
    let show_tokens = width >= 54;
    let nw = 2.max(last.num.to_string().len());
    let tw = s
        .turns
        .iter()
        .map(|t| visible_width(&tokens(t)))
        .fold(visible_width(&tr("metric_tokens")), usize::max);
    let cw = s
        .turns
        .iter()
        .enumerate()
        .map(|(i, t)| visible_width(&estimated_money(t.cost, unpriced_at(i))))
        .fold(visible_width(&tr("col_cost")), usize::max);
    let pw = width.saturating_sub(nw + cw + 4 + if show_tokens { tw + 2 } else { 0 });
    let line = |number: &str, prompt: &str, tokens: &str, cost: &str, accent: bool| {
        let mut result = Row::from(vec![
            Span::styled(cell(number, nw, true), style("dim_text")),
            Span::raw("  "),
            Span::raw(cell(prompt, pw, false)),
        ]);
        if show_tokens {
            result.push_span(Span::styled(
                format!("  {}", cell(tokens, tw, true)),
                style("dim_text"),
            ));
        }
        result.push_span(Span::styled(
            format!("  {}", cell(cost, cw, true)),
            if accent {
                style("accent")
            } else {
                Style::default()
            },
        ));
        result
    };
    body.head.push(
        line(
            "#",
            &tr("col_prompt"),
            &tr("metric_tokens"),
            &tr("col_cost"),
            false,
        )
        .to_string(),
    );
    let peak = s.turns.iter().map(|t| t.cost).fold(0f64, f64::max);
    for (i, turn) in s.turns.iter().enumerate() {
        let row = line(
            &turn.num.to_string(),
            &display(&turn.prompt),
            &tokens(turn),
            &estimated_money(turn.cost, unpriced_at(i)),
            peak > 0. && turn.cost >= peak * 0.75,
        );
        body.rows.push((row.to_string(), row));
    }
    let turn = &s.turns[selected.min(s.turns.len() - 1)];
    body.foot.push(clip(&display(&turn.prompt), width));
    let local = format_local(turn.ts, true).unwrap_or_default();
    let mut details = vec![
        display(&turn.model),
        local.split_whitespace().last().unwrap_or("—").to_owned(),
        duration(turn.wall),
        n("turn_replies", turn.replies),
        n("prompt_tokens", format_tokens(turn.prompt_tokens)),
        symbol("symbols.input_tokens", "↑") + &format_tokens(turn.input_tokens - turn.cache_read),
        symbol("symbols.output_tokens", "↓") + &format_tokens(turn.output_tokens),
    ];
    if turn.cache_read != 0 {
        details.push(n("cached_tokens", format_tokens(turn.cache_read)));
    }
    body.foot.extend(overview_wrap(&details, width));
    body
}

fn model_rows(stats: &JsonMap, width: usize) -> Vec<(String, JsonMap)> {
    let mut items = vec![];
    let separator = symbol("symbols.separator", " · ");
    let labels = |name: &str, subagent: bool| {
        if width < 60 {
            format!(
                "{name}{separator}{}",
                tr(if subagent {
                    "metric_subagents"
                } else {
                    "overview_main_short"
                })
            )
        } else {
            format!(
                "{}{separator}{name}",
                tr(if subagent {
                    "metric_subagents"
                } else {
                    "metric_main"
                })
            )
        }
    };
    if let Some(by_model) = stats.get("by_model").and_then(Value::as_object) {
        for (model, values) in by_model {
            let Some(mut main) = values.as_object().cloned() else {
                continue;
            };
            if let Some(sub) = stats
                .get("subagents_by_model")
                .and_then(|m| m.get(model))
                .and_then(Value::as_object)
            {
                for key in ["input_tokens", "output_tokens", "cache_read_tokens"] {
                    main.insert(key.into(), (number(&main, key) - number(sub, key)).into());
                }
                main.insert(
                    "cost".into(),
                    (amount(&main, "cost") - amount(sub, "cost")).into(),
                );
                items.push((labels(model, true), sub.clone()));
            }
            if number(&main, "input_tokens") != 0
                || number(&main, "output_tokens") != 0
                || amount(&main, "cost") != 0.
                || number(&main, "sessions") != 0
            {
                items.push((labels(model, false), main));
            }
        }
    }
    let total = |m: &JsonMap| number(m, "input_tokens") + number(m, "output_tokens");
    items.sort_by(|(an, a), (bn, b)| {
        amount(b, "cost")
            .total_cmp(&amount(a, "cost"))
            .then_with(|| total(b).cmp(&total(a)))
            .then_with(|| an.as_str().case_fold().cmp(bn.as_str().case_fold()))
    });
    items
}
pub fn section_history(
    width: usize,
    selected: usize,
    period: Option<i64>,
    stats: &JsonMap,
) -> Body {
    let mut body = Body::default();
    body.head.push(
        period
            .map(|p| n("last_n_days", p))
            .unwrap_or_else(|| tr("overall")),
    );
    if number(stats, "total_sessions") == 0 {
        body.selectable = false;
        body.head.push(tr("no_data"));
        return body;
    }
    let total_tokens = number(stats, "total_input_tokens") + number(stats, "total_output_tokens");
    body.head.extend(overview_wrap(
        &[
            money(amount(stats, "total_cost")),
            n("tokens_count", format_tokens(total_tokens)),
            count(number(stats, "total_sessions"), "session"),
            count(number(stats, "total_messages"), "message"),
        ],
        width,
    ));
    body.head.push(String::new());
    let items = model_rows(stats, width);
    if items.is_empty() {
        body.selectable = false;
        return body;
    }
    let tokens =
        |m: &JsonMap| format_tokens(number(m, "input_tokens") + number(m, "output_tokens"));
    let total_cost = items.iter().map(|(_, m)| amount(m, "cost")).sum::<f64>();
    let show_share = width >= 60 && total_cost > 0.;
    let tw = items
        .iter()
        .map(|(_, m)| visible_width(&tokens(m)))
        .fold(visible_width(&tr("metric_tokens")), usize::max);
    let cw = items
        .iter()
        .map(|(_, m)| visible_width(&money(amount(m, "cost"))))
        .fold(visible_width(&tr("col_cost")), usize::max);
    let pw = 4.max(visible_width(&tr("col_share")));
    let nw = width.saturating_sub(tw + cw + 4 + if show_share { pw + 2 } else { 0 });
    let line = |name: &str, token_text: &str, cost: &str, percent: &str| {
        let mut result = Row::from(vec![
            Span::raw(cell(name, nw, false)),
            Span::styled(
                format!("  {}", cell(token_text, tw, true)),
                style("dim_text"),
            ),
            Span::styled(format!("  {}", cell(cost, cw, true)), style("accent")),
        ]);
        if show_share {
            result.push_span(Span::styled(
                format!("  {}", cell(percent, pw, true)),
                style("dim_text"),
            ));
        }
        result
    };
    body.head.push(
        line(
            &tr("col_model"),
            &tr("metric_tokens"),
            &tr("col_cost"),
            &tr("col_share"),
        )
        .to_string(),
    );
    for (name, data) in &items {
        let cost = amount(data, "cost");
        let share = if total_cost == 0. {
            0.
        } else {
            cost / total_cost
        };
        let row = line(
            name,
            &tokens(data),
            &money(cost),
            &format!("{:.0}%", share * 100.),
        );
        body.rows.push((row.to_string(), row));
    }
    let (name, data) = &items[selected.min(items.len() - 1)];
    body.foot.push(clip(name, width));
    let mut details = vec![];
    for (key, noun) in [("sessions", "session"), ("messages", "message")] {
        if data.contains_key(key) {
            details.push(count(number(data, key), noun));
        }
    }
    let cache = number(data, "cache_read_tokens");
    details.extend([
        symbol("symbols.cache_tokens", "↻") + &format_tokens(cache),
        symbol("symbols.input_tokens", "↑") + &format_tokens(number(data, "input_tokens") - cache),
        symbol("symbols.output_tokens", "↓") + &format_tokens(number(data, "output_tokens")),
    ]);
    body.foot.extend(overview_wrap(&details, width));
    body
}

pub type StatisticsQuery = Arc<dyn Fn(Option<i64>) -> Result<JsonMap, String> + Send + Sync>;
fn query_stats(
    query: &StatisticsQuery,
    period: Option<i64>,
    diagnostics: &dyn DiagnosticSink,
) -> JsonMap {
    query(period).unwrap_or_else(|_| {
        diagnostics.record(
            "warning",
            "stats_query_failed",
            "Statistics query failed",
            &JsonMap::new(),
        );
        JsonMap::new()
    })
}
fn more_note(count: usize, up: bool) -> String {
    let indent = current_ui_settings()
        .get("spacing.menu_row_indent", 2.into())
        .as_u64()
        .unwrap_or(2) as usize;
    let arrow = if up {
        symbol("symbols.input_tokens", "↑")
    } else {
        symbol("symbols.output_tokens", "↓")
    };
    let more = t("shell.more_lines", json!({"n":count}).as_object().unwrap())
        .unwrap_or_else(|_| count.to_string());
    format!("{}{arrow} {more}", " ".repeat(indent))
}
fn hints(section: usize) -> String {
    let mut pairs = vec![format!("←→ {}", tr("hint_section"))];
    if section > 0 {
        pairs.push(format!("↑↓ {}", tr("hint_row")));
        if section == 2 {
            pairs.push(format!("p {}", tr("hint_period")));
        } else {
            pairs.push(format!("pgup/pgdn {}", tr("hint_page")));
        }
    }
    pairs.push(format!("esc {}", tr("hint_close")));
    pairs.join(&symbol("symbols.separator", " · "))
}

pub struct StatsOverlay {
    pub snap: Snapshot,
    pub periods: Vec<Option<i64>>,
    pub period: Option<i64>,
    pub section: usize,
    pub sel: [Cell<usize>; 3],
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub settings: Arc<dyn SettingsPort>,
    query: StatisticsQuery,
    coverage: PriceCoverage,
    stats_cache: RefCell<HashMap<Option<i64>, JsonMap>>,
    page: Cell<usize>,
    budget: Cell<usize>,
    hints: [String; 3],
    cache: RefCell<Option<(u64, Vec<Row>)>>,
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
        let mut periods = vec![None, Some(1), Some(7), Some(30)];
        if !periods.contains(&period) {
            periods.insert(1, period);
        }
        let hints = use_ui_settings(settings.clone(), || std::array::from_fn(hints));
        Self {
            snap,
            periods,
            period,
            section: 0,
            sel: Default::default(),
            diagnostics,
            settings,
            query,
            coverage: PriceCoverage::default(),
            stats_cache: Default::default(),
            page: Cell::new(1),
            budget: Cell::new(20),
            hints,
            cache: RefCell::new(None),
            response: None,
            finished: false,
        }
    }
    pub fn attach_result(&mut self) -> oneshot::Receiver<()> {
        let (sender, receiver) = oneshot::channel();
        self.response = Some(sender);
        receiver
    }
    pub fn stats(&self) -> JsonMap {
        self.stats_cache
            .borrow_mut()
            .entry(self.period)
            .or_insert_with(|| query_stats(&self.query, self.period, self.diagnostics.as_ref()))
            .clone()
    }
    pub fn tabs(&self, width: usize) -> String {
        let labels = SECTIONS.map(|name| format!(" {} ", tr(&format!("tab_{name}"))));
        clip(
            &format!("  {}", labels.join("  ")),
            width.saturating_sub(1).max(1),
        )
    }
    fn highlight_tab(&self, row: &mut Row) {
        let text = row.to_string();
        let label = format!(" {} ", tr(&format!("tab_{}", SECTIONS[self.section])));
        if let Some((before, after)) = text.split_once(&label) {
            *row = Row::from(vec![
                Span::styled(before.to_owned(), style("dim_text")),
                Span::styled(label, select().bold()),
                Span::styled(after.to_owned(), style("dim_text")),
            ]);
        }
    }
    pub fn render_frame(&self, width: usize) -> Vec<Row> {
        use_ui_settings(self.settings.clone(), || {
            let mut hasher = DefaultHasher::new();
            (
                width,
                self.section,
                self.sel[self.section].get(),
                self.period,
                self.budget.get(),
                Arc::as_ptr(&self.settings),
            )
                .hash(&mut hasher);
            for key in [
                "language",
                "theme",
                "appearance_revision",
                "colors",
                "menu_icons",
                "symbols",
            ] {
                self.settings
                    .get(key, Value::Null)
                    .to_string()
                    .hash(&mut hasher);
            }
            let key = hasher.finish();
            if let Some((stored, rows)) = self.cache.borrow().as_ref() {
                if *stored == key {
                    return rows.clone();
                }
            }
            let mut rows = self.render_uncached(width);
            if let Some(nav) = rows.get_mut(1) {
                self.highlight_tab(nav);
            }
            self.cache.replace(Some((key, rows.clone())));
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
    fn render_uncached(&self, width: usize) -> Vec<Row> {
        let budget = self.budget.get();
        if self.section == 0 {
            return section_session_priced(
                &self.snap,
                width,
                &self.tabs(width.saturating_sub(6)),
                Some(budget),
                self.coverage.main_unpriced,
            )
            .rows
            .into_iter()
            .map(|(_, row)| row)
            .collect();
        }
        if width < 44 {
            return vec![Row::from(clip(
                &n("overview_min_width", 44),
                width.saturating_sub(1).max(1),
            ))];
        }
        let inner = 88.min(width - 6);
        let content = inner - 4;
        let selected = self.sel[self.section].get();
        let mut body = if self.section == 1 {
            section_turns_priced(&self.snap, content, selected, &self.coverage.turn_unpriced)
        } else {
            section_history(content, selected, self.period, &self.stats())
        };
        let mut available = budget.saturating_sub(
            4 + body.head.len() + body.foot.len() + usize::from(!body.foot.is_empty()),
        );
        if !body.rows.is_empty() && available < 3 {
            body.foot.clear();
            available = budget.saturating_sub(4 + body.head.len());
        }
        if available == 0 {
            body.head.retain(|s| !s.is_empty());
            available = budget.saturating_sub(4 + body.head.len());
        }
        if available == 0 {
            return vec![Row::from(clip(&tr("min_height"), width - 1))];
        }
        self.page.set(available.saturating_sub(2).max(1));
        let selected = selected.min(body.rows.len().saturating_sub(1));
        self.sel[self.section].set(selected);
        let (start, end, above, below) = if available < 3 && !body.rows.is_empty() {
            (selected, selected + 1, 0, 0)
        } else {
            scroll_window(body.rows.len(), selected, available)
        };
        let navigation = self.tabs(inner);
        let title_width = inner.saturating_sub(visible_width(&navigation) + 4);
        let mut metadata = if body.rows.is_empty() {
            String::new()
        } else {
            format!("{}/{}", selected + 1, body.rows.len())
        };
        if self.section == 1 && title_width > 4 {
            metadata = format!(
                "{}  {metadata}",
                clip(
                    &clean(&self.snap.title),
                    title_width.saturating_sub(visible_width(&metadata) + 2)
                )
            );
        }
        let divider = Row::from(format!("  ├{}┤", "─".repeat(inner))).style(style("dim_text"));
        let mut out = vec![
            Row::from(format!("  ╭{}╮", heading(&tr("title"), inner))).style(style("dim_text")),
            Row::from(navigation_line(&navigation, &metadata, inner)),
            divider.clone(),
        ];
        let framed = |s: &str, st: Style| {
            Row::from(vec![
                Span::raw("  │  ").style(style("dim_text")),
                Span::styled(cell(s, content, false), st),
                Span::raw("  │").style(style("dim_text")),
            ])
        };
        let note = |n, up| {
            Row::from(format!("  │{}│", cell(&more_note(n, up), inner, false)))
                .style(style("dim_text"))
        };
        for (i, line) in body.head.iter().enumerate() {
            let paint = if self.section == 2 && i == 0 {
                Style::default().bold()
            } else if i + 1 == body.head.len() {
                style("dim_text")
            } else {
                Style::default()
            };
            out.push(framed(line, paint));
        }
        if above > 0 {
            out.push(note(above, true));
        }
        for i in start..end {
            let (plain, styled) = &body.rows[i];
            let mut row = Row::from(Span::raw("  │").style(style("dim_text")));
            if i == selected && body.selectable {
                let cursor = symbol("menu_icons.cursor", "❯");
                row.push_span(Span::styled(
                    cursor.clone(),
                    select().patch(style("accent")).bold(),
                ));
                row.push_span(Span::styled(
                    cell(
                        &format!(" {plain}  "),
                        inner.saturating_sub(visible_width(&cursor)),
                        false,
                    ),
                    select(),
                ));
            } else {
                row.push_span(Span::raw("  "));
                row.spans.extend(styled.spans.iter().cloned());
                row.push_span(Span::raw("  "));
            }
            row.push_span(Span::raw("│").style(style("dim_text")));
            out.push(row);
        }
        if below > 0 {
            out.push(note(below, false));
        }
        if !body.foot.is_empty() {
            out.push(divider);
            for (i, line) in body.foot.iter().enumerate() {
                out.push(framed(
                    line,
                    if i == 0 {
                        Style::default().bold()
                    } else {
                        style("dim_text")
                    },
                ));
            }
        }
        out.push(Row::from(format!("  ╰{}╯", "─".repeat(inner))).style(style("dim_text")));
        out
    }
    fn move_by(&self, delta: isize) {
        let sel = &self.sel[self.section];
        sel.set(sel.get().saturating_add_signed(delta));
    }
}
impl Overlay for StatsOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            expand_height: true,
            ..Default::default()
        }
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_frame(width as usize)))
    }
    fn set_viewport(&self, rows: usize, _cursor: usize) {
        self.budget.set(rows);
    }
    fn hint(&self) -> &str {
        &self.hints[self.section]
    }
    fn version(&self) -> Option<Value> {
        Some(json!([
            self.section,
            self.sel[self.section].get(),
            self.period
        ]))
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
    fn handle_key(&mut self, key: &str, _event: Option<&Event>) -> bool {
        match key {
            "escape" | "c-c" | "q" | "Q" => {
                self.finished = true;
                if let Some(tx) = self.response.take() {
                    let _ = tx.send(());
                }
                return true;
            }
            "left" | "h" => self.section = (self.section + SECTIONS.len() - 1) % SECTIONS.len(),
            "right" | "l" | "tab" => self.section = (self.section + 1) % SECTIONS.len(),
            "up" | "k" => self.move_by(-1),
            "down" | "j" => self.move_by(1),
            "pageup" => self.move_by(-(self.page.get() as isize)),
            "pagedown" => self.move_by(self.page.get() as isize),
            "home" => self.sel[self.section].set(0),
            "end" => self.move_by(10_000),
            "p" | "P" if self.section == 2 => {
                let index = self
                    .periods
                    .iter()
                    .position(|value| *value == self.period)
                    .unwrap_or(0);
                self.period = self.periods[(index + 1) % self.periods.len()];
                self.sel[2].set(0);
            }
            "1" | "2" | "3" => self.section = (key.as_bytes()[0] - b'1') as usize,
            _ => {}
        }
        self.cache.replace(None);
        true
    }
}

pub fn flat(body: Body) -> Vec<String> {
    let gutter = current_ui_settings()
        .get("spacing.stats_gutter", 1.into())
        .as_u64()
        .unwrap_or(1)
        .saturating_sub(1);
    let prefix = " ".repeat(gutter as usize);
    let mut out = body.head;
    out.extend(body.rows.into_iter().map(|(plain, _)| {
        if plain.is_empty() {
            plain
        } else {
            format!("{prefix}{plain}")
        }
    }));
    out.extend(body.foot);
    out
}
pub fn static_summary(
    snap: &Snapshot,
    period: Option<i64>,
    query: &StatisticsQuery,
    diagnostics: &dyn DiagnosticSink,
) -> String {
    static_summary_priced(snap, period, query, diagnostics, false)
}

fn static_summary_priced(
    snap: &Snapshot,
    period: Option<i64>,
    query: &StatisticsQuery,
    diagnostics: &dyn DiagnosticSink,
    unpriced_main: bool,
) -> String {
    let width = 78;
    let stats = query_stats(query, period, diagnostics);
    let mut out = vec![];
    if !snap.turns.is_empty() && period.is_none() {
        out.push(section_session_priced(snap, width, "", None, unpriced_main).plain());
        out.push(String::new());
    }
    out.extend(flat(section_history(width, 0, period, &stats)));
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
    let (snap, coverage) = collect_priced(&session.lock(), active_model, catalog.as_ref())?;
    let query: StatisticsQuery = Arc::new(move |days| sessions.get_statistics(days));
    let Some(shell) = shell else {
        ui.notice(use_ui_settings(settings, || {
            static_summary_priced(
                &snap,
                period,
                &query,
                diagnostics.as_ref(),
                coverage.main_unpriced,
            )
        }));
        return Ok(());
    };
    let mut overlay = StatsOverlay::new(snap, period, query, diagnostics, settings);
    overlay.coverage = coverage;
    let receiver = overlay.attach_result();
    shell
        .send(ShellUpdate::Stats(Box::new(overlay)))
        .map_err(|_| "Terminal shell unavailable".to_owned())?;
    receiver
        .await
        .map_err(|_| "Statistics overlay closed".to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn private_statistics_view_distinguishes_unpriced_from_known_zero() {
        let snapshot = Snapshot {
            billed_input: 100,
            output: 10,
            turns: vec![Turn {
                num: 1,
                prompt: "Fixture".into(),
                input_tokens: 100,
                output_tokens: 10,
                ..Default::default()
            }],
            ..Default::default()
        };
        let unknown = section_session_priced(&snapshot, 110, "", None, true).plain();
        assert!(
            unknown.contains("—") && !unknown.contains("$0"),
            "{unknown}"
        );
        assert!(section_session(&snapshot, 110, "", None)
            .plain()
            .contains("$0"));
        let unknown_turn = section_turns_priced(&snapshot, 100, 0, &[true]).plain();
        assert!(
            unknown_turn.contains("—") && !unknown_turn.contains("$0"),
            "{unknown_turn}"
        );
    }
}
