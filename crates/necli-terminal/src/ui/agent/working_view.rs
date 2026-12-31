//! Per-turn accounting, status updates and Ratatui rendering.
use super::super::{
    configuration::{
        i18n::{format_duration, t as translate},
        legacy_read::ui_for_render,
        themes::t,
    },
    formatting::format_tokens,
    text_layout::clip_visible,
};
use crate::{
    application::{agent::context::SharedContext, sessions::accounting::read_price_quote},
    core::models::{
        primitives::JsonMap,
        usage::{cache_cost_params, cache_read_part, input_cost_with_cache, usage_parts},
    },
    infrastructure::tools::runtime::background::monotonic,
    interfaces::shared::formatting::estimated_cost,
};
use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
};
use serde_json::{json, Value};
use std::{collections::HashSet, sync::Arc};
pub const _FINISH_WORKED: &str = "worked";
pub const _FINISH_STOPPED: &str = "stopped";
pub const _FINISH_INTERRUPTED: &str = "interrupted";

pub(super) fn tr_args(key: &str, args: Value) -> String {
    translate(key, args.as_object().unwrap()).unwrap_or_else(|_| key.into())
}
pub(super) fn tr(key: &str) -> String {
    translate(key, &JsonMap::new()).unwrap_or_else(|_| key.into())
}
pub(super) fn cfg(key: &str) -> String {
    ui_for_render()
        .get(key, Value::Null)
        .as_str()
        .unwrap_or_default()
        .to_owned()
}
pub(super) fn limit(key: &str, fallback: usize) -> usize {
    ui_for_render()
        .get(key, json!(fallback))
        .as_u64()
        .unwrap_or(fallback as u64) as usize
}
pub(super) fn style(key: &str) -> Style {
    if key == "secondary" {
        let definition = cfg("styles.secondary");
        return if definition.is_empty() {
            Style::default().fg(Color::DarkGray)
        } else {
            super::markdown::rich_style(&definition)
        };
    }
    t(key, None)
        .ok()
        .and_then(|s| s.parse::<Color>().ok())
        .map_or_else(Style::default, |color| Style::default().fg(color))
}
pub(super) fn strong(key: &str) -> Style {
    let definition = cfg("styles.strong");
    let base = if definition.is_empty() {
        Style::default().add_modifier(Modifier::BOLD)
    } else {
        super::markdown::rich_style(&definition)
    };
    base.patch(style(key))
}
pub fn _retry_reason(error: Option<&str>) -> String {
    let text = error
        .unwrap_or_default()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    if text.is_empty() {
        return text;
    }
    let lowered = text.to_lowercase();
    for (needles, key) in [
        (
            &["429", "rate limit", "resource_exhausted"][..],
            "working.retry_rate_limit",
        ),
        (
            &["401", "invalid_api_key", "unauthorized", "403"][..],
            "working.retry_auth",
        ),
        (&["timeout", "timed out"][..], "working.retry_timeout"),
        (
            &["connection", "peer closed"][..],
            "working.retry_connection",
        ),
        (
            &["incomplete chunked read", "terminal event"][..],
            "working.retry_dropped",
        ),
    ] {
        if needles.iter().any(|needle| lowered.contains(needle)) {
            return tr(key);
        }
    }
    clip_visible(&text, limit("limits.retry_reason_width", 90), "…")
}
pub fn _darken(color: &str, factor: f64) -> Option<String> {
    let raw = color.strip_prefix('#').unwrap_or(color);
    let raw = if raw.len() == 3 {
        raw.chars().flat_map(|c| [c, c]).collect::<String>()
    } else {
        raw.into()
    };
    if raw.len() != 6 || !raw.is_ascii() {
        return None;
    }
    let mut shaded = String::from("#");
    for i in [0, 2, 4] {
        let channel = u8::from_str_radix(&raw[i..i + 2], 16).ok()?;
        let value = (channel as f64 * factor.clamp(0., 1.)).round_ties_even() as u8;
        shaded.push_str(&format!("{value:02x}"));
    }
    Some(shaded)
}
fn suffix(header: &mut Line<'static>, model: &str, elapsed: f64) {
    if !model.is_empty() {
        header.push_span(Span::styled(format!(" ({model})"), style("secondary")))
    }
    header.push_span(Span::styled(
        format!(" {}", format_duration(elapsed, false, false)),
        style("secondary"),
    ))
}
pub fn _finished_header(elapsed: f64, outcome: &str, stopping: bool, model: &str) -> Line<'static> {
    let (icon, label, mut paint) = match outcome {
        "failed" => ("symbols.error", "status.failed", strong("error")),
        _FINISH_INTERRUPTED => ("symbols.stopped", "status.interrupted", strong("error")),
        _FINISH_STOPPED => (
            "symbols.stopped",
            if stopping {
                "status.stopping"
            } else {
                "status.stopped"
            },
            strong("warning"),
        ),
        _ => ("symbols.done", "status.worked", strong("success")),
    };
    if outcome == _FINISH_INTERRUPTED {
        let factor = ui_for_render()
            .get("animation.error_brightness", json!(1.))
            .as_f64()
            .unwrap_or(1.);
        if let Some(color) = t("error", None)
            .ok()
            .and_then(|c| _darken(&c, factor))
            .and_then(|c| c.parse::<Color>().ok())
        {
            paint = paint.fg(color);
        }
    }
    let mut header = Line::from(Span::styled(format!("{} {}", cfg(icon), tr(label)), paint));
    suffix(&mut header, model, elapsed);
    header
}
pub fn _waiting_header(elapsed: f64, model: &str) -> Line<'static> {
    let mut header = Line::from(Span::styled(
        format!("{} {}", cfg("symbols.waiting"), tr("status.waiting")),
        strong("dim_text"),
    ));
    suffix(&mut header, model, elapsed);
    header
}

/// The turn owns the text, metrics and elapsed-time display. The shell can
/// resample only the label's color wave between otherwise expensive previews.
pub struct WorkingShimmer {
    started_at: f64,
    label: String,
    base: Style,
    dim: Style,
    rgb: Option<[u8; 3]>,
    cycle: f64,
    step: f64,
    offset: f64,
    radius: f64,
    depth: f64,
    threshold: f64,
}

impl WorkingShimmer {
    fn new(started_at: f64) -> Self {
        let label = tr("status.working");
        let accent = t("accent", None).unwrap_or_default();
        let animation = ui_for_render().get("animation", json!({}));
        let val = |key: &str, default: f64| animation[key].as_f64().unwrap_or(default);
        let base = strong("accent");
        let rgb = match _darken(&accent, 1.).and_then(|s| s.parse::<Color>().ok()) {
            Some(Color::Rgb(r, g, b)) => Some([r, g, b]),
            _ => None,
        };
        Self {
            started_at,
            base,
            dim: base.patch(style("secondary")).patch(style("accent")),
            rgb,
            cycle: label.chars().count() as f64 + val("shimmer_padding", 4.),
            label,
            step: val("shimmer_step_seconds", 0.1),
            offset: val("shimmer_offset", 0.),
            radius: val("shimmer_radius", 2.),
            depth: val("shimmer_depth", 0.5),
            threshold: val("shimmer_dim_threshold", 0.5),
        }
    }

    fn paint(&self, index: usize, elapsed: f64) -> Style {
        let position = (elapsed / self.step) % self.cycle - self.offset;
        let strength = (1. - (index as f64 - position).abs() / self.radius).max(0.);
        if let Some(rgb) = self.rgb {
            let factor = (1. - self.depth * strength).clamp(0., 1.);
            let [r, g, b] = rgb.map(|c| (c as f64 * factor).round_ties_even() as u8);
            self.base.fg(Color::Rgb(r, g, b))
        } else if strength > self.threshold {
            self.dim
        } else {
            self.base
        }
    }

    fn line(&self) -> Line<'static> {
        let elapsed = monotonic() - self.started_at;
        self.label
            .chars()
            .enumerate()
            .map(|(i, c)| Span::styled(c.to_string(), self.paint(i, elapsed)))
            .collect()
    }

    pub(crate) fn advance(&self, line: &mut Line<'static>) -> Option<bool> {
        self.advance_at(line, monotonic() - self.started_at)
    }

    fn advance_at(&self, line: &mut Line<'static>, elapsed: f64) -> Option<bool> {
        let prefix = line.spans.get_mut(..self.label.chars().count())?;
        // Never recolor a later status, a different language or a transcript.
        if prefix.is_empty()
            || !prefix
                .iter()
                .zip(self.label.chars())
                .all(|(span, c)| span.content.chars().eq(std::iter::once(c)))
        {
            return None;
        }
        let mut changed = false;
        for (i, span) in prefix.iter_mut().enumerate() {
            let style = self.paint(i, elapsed);
            changed |= span.style != style;
            span.style = style;
        }
        Some(changed)
    }
}

pub struct WorkingRound {
    pub model: String,
    pub index: i64,
    pub started_at: f64,
    pub finished_at: Option<f64>,
    pub token_estimate: i64,
    pub estimated_output_tokens: i64,
    pub cache_read_tokens: i64,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub subagent_input_tokens: i64,
    pub subagent_output_tokens: i64,
    pub subagent_cache_read_tokens: i64,
    pub ai_requests: i64,
    pub subagent_ai_requests: i64,
    pub subagent_calls: i64,
    pub(super) cost: Option<f64>,
    pub(super) subagent_cost: Option<f64>,
    pub(super) worker_usage: JsonMap,
    pub _started_stream_indexes: HashSet<i64>,
    pub _usage_accounted_stream_indexes: HashSet<i64>,
    pub current: String,
    pub retry_status: String,
    pub declared_calls: usize,
    pub calls: Vec<String>,
    pub active_calls: Vec<(String, String)>,
    pub active: bool,
    pub waiting: bool,
    pub outcome: String,
    pub context: Option<SharedContext>,
    pub refresh: Option<Arc<dyn Fn() + Send + Sync>>,
}
impl Default for WorkingRound {
    fn default() -> Self {
        Self::new("", 1)
    }
}
impl WorkingRound {
    pub fn new(model: &str, index: i64) -> Self {
        let mut round = Self {
            model: model.into(),
            index,
            started_at: monotonic(),
            finished_at: None,
            token_estimate: 0,
            estimated_output_tokens: 0,
            cache_read_tokens: 0,
            input_tokens: 0,
            output_tokens: 0,
            subagent_input_tokens: 0,
            subagent_output_tokens: 0,
            subagent_cache_read_tokens: 0,
            ai_requests: 0,
            subagent_ai_requests: 0,
            subagent_calls: 0,
            cost: Some(0.),
            subagent_cost: None,
            worker_usage: JsonMap::new(),
            _started_stream_indexes: HashSet::new(),
            _usage_accounted_stream_indexes: HashSet::new(),
            current: String::new(),
            retry_status: String::new(),
            declared_calls: 0,
            calls: vec![],
            active_calls: vec![],
            active: true,
            waiting: false,
            outcome: _FINISH_WORKED.into(),
            context: None,
            refresh: None,
        };
        round.start();
        round.begin_stream(model, index);
        round
    }
    pub fn start(&mut self) {
        self.current = tr("working.waiting");
        self.invalidate()
    }
    pub fn begin_stream(&mut self, model: &str, index: i64) {
        if !self.active {
            return;
        }
        if self.waiting {
            self._started_stream_indexes.clear();
            self._usage_accounted_stream_indexes.clear();
        }
        self.waiting = false;
        self.retry_status.clear();
        if !model.is_empty() {
            self.model = model.into();
        }
        self.index = index;
        if !self._started_stream_indexes.insert(index) {
            self.invalidate();
            return;
        }
        self.ai_requests += 1;
        self.estimated_output_tokens += std::mem::take(&mut self.token_estimate);
        self.current = tr("working.waiting");
        self.invalidate();
    }
    pub fn elapsed(&self) -> f64 {
        (self.finished_at.unwrap_or_else(monotonic) - self.started_at).max(0.)
    }
    pub fn call_count(&self) -> usize {
        self.declared_calls.max(self.calls.len())
    }
    pub fn set_retry_status(&mut self, attempt: i64, total: i64, error: Option<&str>) {
        if !self.active {
            return;
        }
        self.retry_status = tr_args("working.retrying", json!({"attempt":attempt,"total":total}));
        let reason = _retry_reason(error);
        if !reason.is_empty() {
            self.retry_status.push_str(" — ");
            self.retry_status.push_str(&reason)
        }
        self.invalidate()
    }
    pub fn clear_retry_status(&mut self) {
        if !self.retry_status.is_empty() {
            self.retry_status.clear();
            self.invalidate()
        }
    }
    pub fn update_stream(&mut self, text: &str, current_call: &str) {
        if !self.active {
            return;
        }
        self.retry_status.clear();
        if !text.is_empty() {
            self.token_estimate = self.token_estimate.max(text.chars().count() as i64 / 4);
        }
        self.current = if current_call.is_empty() {
            tr("working.responding")
        } else {
            current_call.into()
        };
        self.invalidate()
    }
    pub fn set_usage(&mut self, usage: Option<&JsonMap>, stream_index: Option<i64>) {
        if let Some(index) = stream_index {
            if !self._usage_accounted_stream_indexes.insert(index) {
                return;
            }
        }
        let (input, output) = usage_parts(usage);
        let cache = cache_read_part(usage);
        if cache != 0 || input != 0 || output != 0 {
            self.cost = self.cost.and_then(|total| {
                let (price_in, price_out) = read_price_quote(usage)??;
                let mut params = cache_cost_params(usage);
                params.cache_read_tokens = cache;
                Some(
                    total
                        + input_cost_with_cache(input, price_in, params)
                        + output as f64 * price_out / 1_000_000.,
                )
            });
            self.cache_read_tokens += cache;
            self.input_tokens += input;
            self.output_tokens += output;
        } else {
            self.cost = None;
            self.estimated_output_tokens += self.token_estimate;
        }
        self.token_estimate = 0;
        self.invalidate()
    }
    pub fn add_subagent_usage(&mut self, input: i64, output: i64, cache: i64) {
        self.subagent_input_tokens += input;
        self.subagent_output_tokens += output;
        self.subagent_cache_read_tokens += cache;
        self.invalidate()
    }
    pub fn observe_calls(&mut self, names: &[String]) {
        let calls = names.iter().filter(|n| !n.is_empty()).collect::<Vec<_>>();
        self.declared_calls = self.declared_calls.max(calls.len());
        if self.calls.is_empty() {
            if let Some(name) = calls.first() {
                self.current = (*name).clone();
            }
        }
        self.invalidate()
    }
    pub fn begin_call(&mut self, name: &str, detail: &str) {
        if !self.active {
            return;
        }
        self.waiting = false;
        self.calls.push(name.into());
        self.current = if detail.is_empty() {
            name.into()
        } else {
            format!("{name}{}{detail}", cfg("symbols.separator"))
        };
        self.active_calls.push((name.into(), self.current.clone()));
        self.invalidate()
    }
    pub fn finish_call(&mut self, name: &str) {
        if !self.active {
            return;
        }
        if let Some(index) = self
            .active_calls
            .iter()
            .rposition(|(n, _)| name.is_empty() || name == n)
        {
            self.active_calls.remove(index);
        }
        self.current = self
            .active_calls
            .last()
            .map(|(_, s)| s.clone())
            .unwrap_or_else(|| tr("working.processing"));
        self.invalidate()
    }
    pub fn mark_waiting(&mut self) {
        if self.active && !self.waiting {
            self.waiting = true;
            self.invalidate()
        }
    }
    pub fn invalidate(&self) {
        if let Some(refresh) = &self.refresh {
            refresh()
        }
    }
    pub fn _shimmer(&self) -> Line<'static> {
        WorkingShimmer::new(self.started_at).line()
    }
    pub fn _interrupt_outcome(&self) -> &'static str {
        if let Some(ctx) = &self.context {
            let Some(ctx) = ctx.try_lock() else {
                return _FINISH_WORKED;
            };
            if ctx.hard_interrupted || ctx.interrupt_level >= 2 {
                return _FINISH_INTERRUPTED;
            }
            if ctx.interrupt_level == 1 {
                return _FINISH_STOPPED;
            }
        }
        _FINISH_WORKED
    }
    pub fn render(&self, final_frame: bool) -> Vec<Line<'static>> {
        self.frame(final_frame).0
    }

    pub(crate) fn frame(&self, final_frame: bool) -> (Vec<Line<'static>>, Option<WorkingShimmer>) {
        let mut shimmer = None;
        let outcome = self._interrupt_outcome();
        let header = if final_frame {
            _finished_header(self.elapsed(), &self.outcome, false, &self.model)
        } else if outcome != _FINISH_WORKED {
            _finished_header(
                self.elapsed(),
                outcome,
                outcome == _FINISH_STOPPED,
                &self.model,
            )
        } else if self.waiting {
            _waiting_header(self.elapsed(), &self.model)
        } else {
            let mut line = if self.retry_status.is_empty() {
                let wave = WorkingShimmer::new(self.started_at);
                let label = wave.line();
                if self.active {
                    shimmer = Some(wave);
                }
                label
            } else {
                Line::from(Span::styled(self.retry_status.clone(), strong("warning")))
            };
            suffix(&mut line, &self.model, self.elapsed());
            line
        };
        if final_frame && self.outcome == "failed" && self.ai_requests == 0 {
            return (vec![header], None);
        }
        let has_subagents = [
            self.subagent_ai_requests,
            self.subagent_calls,
            self.subagent_input_tokens,
            self.subagent_output_tokens,
            self.subagent_cache_read_tokens,
        ]
        .into_iter()
        .any(|n| n != 0);
        let branch = |key| {
            let prefix = cfg(key);
            if final_frame || self.waiting || outcome != _FINISH_WORKED {
                prefix
            } else {
                prefix.trim_start_matches(' ').to_owned()
            }
        };
        let mut details = Line::default();
        if has_subagents {
            details.push_span(Span::styled(
                branch("symbols.summary_branch"),
                style("dim_text"),
            ));
            details.push_span(Span::styled(
                format!("{} ", tr("status.main")),
                style("fg_primary"),
            ));
        } else {
            details.push_span(Span::styled(
                format!("  {} ", cfg("symbols.summary_prefix").trim_end()),
                style("dim_text"),
            ));
        }
        let metrics =
            |requests: i64, calls: i64, cache: i64, input: i64, output: i64, estimate: bool| {
                let sep = cfg("symbols.separator");
                let prefix = if estimate { "~" } else { "" };
                format!(
                    "{requests} {}{sep}{calls} {}{sep}{}{} {}{} {}{prefix}{}",
                    cfg("symbols.requests"),
                    cfg("symbols.calls"),
                    cfg("symbols.cache_tokens"),
                    format_tokens(cache),
                    cfg("symbols.input_tokens"),
                    format_tokens(input - cache),
                    cfg("symbols.output_tokens"),
                    format_tokens(output)
                )
            };
        let primary = style("fg_primary");
        let secondary = style("secondary");
        let estimate = self.estimated_output_tokens + self.token_estimate;
        let output = self.output_tokens + estimate;
        details.spans.extend([
            Span::styled(
                format!("{} {}", self.ai_requests, cfg("symbols.requests")),
                primary,
            ),
            Span::styled(cfg("symbols.separator"), secondary),
            Span::styled(
                format!("{} {}", self.call_count(), cfg("symbols.calls")),
                primary,
            ),
            Span::styled(cfg("symbols.separator"), secondary),
            Span::styled(
                format!(
                    "{}{}",
                    cfg("symbols.cache_tokens"),
                    format_tokens(self.cache_read_tokens)
                ),
                primary,
            ),
            Span::styled(" ", secondary),
            Span::styled(
                format!(
                    "{}{}",
                    cfg("symbols.input_tokens"),
                    format_tokens(self.input_tokens - self.cache_read_tokens)
                ),
                primary,
            ),
            Span::styled(" ", secondary),
            Span::styled(
                format!(
                    "{}{}{}",
                    cfg("symbols.output_tokens"),
                    if estimate == 0 { "" } else { "~" },
                    format_tokens(output)
                ),
                primary,
            ),
        ]);
        let append_cost = |line: &mut Line<'static>, cost: Option<f64>| {
            if final_frame && !self.active {
                if let Some(cost) = cost {
                    line.push_span(Span::styled(cfg("symbols.separator"), secondary));
                    line.push_span(Span::styled(estimated_cost(Some(cost)), primary));
                }
            }
        };
        append_cost(&mut details, self.cost);
        let mut lines = vec![header, details];
        if has_subagents {
            let mut workers = Line::styled(branch("symbols.summary_last"), style("dim_text"));
            workers.push_span(Span::styled(
                format!(
                    "{} {}",
                    tr("status.subagents"),
                    metrics(
                        self.subagent_ai_requests,
                        self.subagent_calls,
                        self.subagent_cache_read_tokens,
                        self.subagent_input_tokens,
                        self.subagent_output_tokens,
                        false
                    )
                ),
                style("fg_primary"),
            ));
            append_cost(&mut workers, self.subagent_cost);
            lines.push(workers);
        }
        (lines, shimmer)
    }
    /// The parent projection commits this summary to the render store and session.
    pub fn finish(&mut self, outcome: Option<&str>) -> Option<JsonMap> {
        if !self.active {
            return None;
        }
        self.active = false;
        self.waiting = false;
        self.finished_at = Some(monotonic());
        self.outcome = outcome.unwrap_or_else(|| self._interrupt_outcome()).into();
        if let Some(last) = self.calls.last() {
            self.current = last.clone();
        } else if self.current == tr("working.waiting") {
            self.current = tr("working.processing")
        }
        let output = self.output_tokens + self.estimated_output_tokens + self.token_estimate;
        let estimated = self.estimated_output_tokens != 0 || self.token_estimate != 0;
        if estimated || (self.input_tokens == 0 && output == 0) {
            self.cost = None;
        }
        self.invalidate();
        json!({
            "cost":self.cost,"subagent_cost":self.subagent_cost,
            "model":self.model,"elapsed":self.elapsed(),"ai_requests":self.ai_requests,"calls":self.call_count(),"cache_read_tokens":self.cache_read_tokens,
            "input_tokens":self.input_tokens,"output_tokens":output,"output_estimated":estimated,
            "subagent_input_tokens":self.subagent_input_tokens,"subagent_output_tokens":self.subagent_output_tokens,"subagent_cache_read_tokens":self.subagent_cache_read_tokens,
            "subagent_ai_requests":self.subagent_ai_requests,"subagent_calls":self.subagent_calls,
            "tokens":self.input_tokens+output+self.subagent_input_tokens+self.subagent_output_tokens,"current":self.current,"outcome":self.outcome,
        }).as_object().cloned()
    }
}

#[cfg(test)]
mod shimmer_tests {
    use super::*;
    use ratatui::style::Stylize;

    #[test]
    fn only_a_live_working_label_owns_the_color_clock() {
        let mut round = WorkingRound::new("fixture", 1);
        assert!(round.frame(false).1.is_some());
        assert!(round.frame(true).1.is_none());
        round.mark_waiting();
        assert!(round.frame(false).1.is_none());
        round.begin_stream("", 2);
        round.set_retry_status(1, 3, None);
        assert!(round.frame(false).1.is_none());
        round.clear_retry_status();
        assert!(round.frame(false).1.is_some());
        round.finish(None);
        assert!(round.frame(false).1.is_none());
    }

    #[test]
    fn intermediate_frames_preserve_the_label_and_use_the_original_wave() {
        for label in ["Working", "Работаю"] {
            let wave = WorkingShimmer {
                label: label.into(),
                started_at: monotonic(),
                base: Style::default().bold(),
                dim: Style::default().dim(),
                rgb: Some([249, 153, 80]),
                cycle: 13.,
                step: 0.275,
                offset: 3.,
                radius: 2.1,
                depth: 0.75,
                threshold: 0.45,
            };
            let mut line = wave.line();
            let suffix = Span::styled(" (fixture) 3s", Style::default().italic());
            line.push_span(suffix.clone());
            let width = line.width();
            let mut previous = None::<u8>;
            let mut changes = 0;
            for step in 0..110 {
                let elapsed = step as f64 * 0.033;
                changes += usize::from(wave.advance_at(&mut line, elapsed).unwrap());
                assert_eq!(wave.advance_at(&mut line, elapsed), Some(false));
                assert_eq!(line.width(), width);
                assert_eq!(line.to_string(), format!("{label} (fixture) 3s"));
                assert_eq!(line.spans.last(), Some(&suffix));
                let position = (elapsed / 0.275) % 13. - 3.;
                for i in 0..7 {
                    let strength = (1. - (i as f64 - position).abs() / 2.1).max(0.);
                    let shade = _darken("#f99950", 1. - 0.75 * strength).unwrap();
                    assert_eq!(
                        line.spans[i].style.fg,
                        Some(shade.parse::<Color>().unwrap())
                    );
                }
                let Color::Rgb(red, _, _) = line.spans[0].style.fg.unwrap() else {
                    unreachable!()
                };
                if let Some(old) = previous {
                    assert!(red.abs_diff(old) <= 11);
                }
                previous = Some(red);
            }
            assert!(changes > 75 && changes < 100);
            let mut other = Line::from("Waiting (fixture) 3s");
            assert_eq!(wave.advance_at(&mut other, 1.), None);
            assert_eq!(other.to_string(), "Waiting (fixture) 3s");
        }
    }
}
