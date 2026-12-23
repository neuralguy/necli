//! CLI run tracking, bounded execution logs and keyboard selection.
pub use super::subagent_read_model::SubagentBuffer;
use super::{
    super::{
        configuration::i18n::format_duration,
        text_layout::{clip_visible, visible_width, wrap_visible},
    },
    subagent_read_model::ChangeCallback,
    subagent_renderer::{ExecutionLineCache, SubagentRenderer},
    tool_read_model::tool_title_arg,
    working_view::{cfg, limit, strong, style, tr, tr_args},
};
use crate::{
    application::sessions::service::SharedSession,
    core::{
        model_mapper::value_text,
        models::primitives::JsonMap,
        ports::{cancellation::SubagentControlPort, diagnostics::DiagnosticSink},
    },
    infrastructure::tools::runtime::background::monotonic,
};
use parking_lot::Mutex;
use ratatui::text::{Line, Span};
use serde_json::{json, Value};
use std::{
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};

pub type SharedBuffer = Arc<Mutex<SubagentBuffer>>;
type Lines = Vec<Line<'static>>;
static RUN_SEQ: AtomicU64 = AtomicU64::new(1);
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
pub fn _w() -> usize {
    let cap = limit("subagent.max_width", 0);
    let width = crossterm::terminal::size()
        .map(|s| s.0 as usize)
        .unwrap_or(80);
    if cap == 0 {
        width
    } else {
        cap.min(width)
    }
}
pub fn _term_rows() -> usize {
    crossterm::terminal::size()
        .map(|s| s.1 as usize)
        .unwrap_or(24)
}
pub fn _one_line(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}
pub fn _short(text: &str, limit: usize) -> String {
    clip_visible(text.trim(), limit, "…")
}
pub fn _wrap_words(text: &str, width: usize, max: Option<usize>) -> Vec<String> {
    _wrap_words_with(text, width, max, wrap_visible)
}

pub fn _wrap_words_with(
    text: &str,
    width: usize,
    max: Option<usize>,
    wrap: impl Fn(&str, usize) -> Vec<String>,
) -> Vec<String> {
    if text.is_empty() {
        return vec![String::new()];
    }
    let width = width.max(8);
    let mut lines = vec![];
    let mut current = String::new();
    for word in text.split_whitespace() {
        let mut parts = wrap(word, width);
        let word = parts.pop().unwrap_or_default();
        if !parts.is_empty() {
            if !current.is_empty() {
                lines.push(std::mem::take(&mut current));
            }
            lines.extend(parts);
            if let Some(max) = max.filter(|m| lines.len() >= *m) {
                lines.truncate(max);
                return lines;
            }
        }
        if current.is_empty() {
            current = word
        } else if visible_width(&current) + 1 + visible_width(&word) <= width {
            current.push(' ');
            current.push_str(&word)
        } else {
            lines.push(std::mem::replace(&mut current, word));
            if let Some(max) = max.filter(|m| lines.len() >= *m) {
                lines.truncate(max);
                return lines;
            }
        }
    }
    if !current.is_empty() || lines.is_empty() {
        lines.push(current);
    }
    lines
}
pub fn _full_argument_lines(tool_name: &str, arguments: &JsonMap) -> Vec<String> {
    let mut filtered = arguments.clone();
    let title = if tool_name == "shell" {
        "command"
    } else {
        tool_title_arg(tool_name).unwrap_or_default()
    };
    filtered.shift_remove(title);
    _full_value_lines(&Value::Object(filtered), "")
}
pub fn _full_value_lines(value: &Value, prefix: &str) -> Vec<String> {
    let mut lines = vec![];
    match value {
        Value::Object(map) => {
            for (key, item) in map {
                if item.is_array() || item.is_object() {
                    lines.push(format!("{prefix}{key}:"));
                    lines.extend(_full_value_lines(item, &format!("{prefix}  ")));
                } else {
                    lines.push(format!("{prefix}{key}: {}", value_text(item)))
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                if item.is_array() || item.is_object() {
                    lines.extend(_full_value_lines(item, &format!("{prefix}  ")))
                } else {
                    lines.push(format!("{prefix}- {}", value_text(item)))
                }
            }
        }
        _ => lines.push(format!("{prefix}{}", value_text(value))),
    }
    lines
}
pub fn _wrap_preserve(text: &str, width: usize) -> Vec<String> {
    let width = width.max(8);
    if text.is_empty() {
        return vec![String::new()];
    }
    text.lines()
        .flat_map(|s| {
            if s.is_ascii() && s.len() <= width {
                vec![s.to_owned()]
            } else {
                _wrap_words(s, width, None)
            }
        })
        .collect()
}
pub fn _viewport(total: usize, budget: usize, anchor: usize) -> (usize, usize) {
    if budget == 0 || total <= budget {
        return (0, total);
    }
    let usable = budget.saturating_sub(1).max(1);
    let start = anchor.saturating_sub(usable / 2).min(total - usable);
    (start, start + usable)
}
fn phases(buffers: &[SharedBuffer]) -> Vec<String> {
    let mut unique = vec![];
    for b in buffers {
        let b = b.lock();
        if !b.phase.is_empty() && !unique.contains(&b.phase) {
            unique.push(b.phase.clone());
        }
    }
    unique
}
pub fn _derive_run_name(buffers: &[SharedBuffer]) -> String {
    let phases = phases(buffers);
    if phases.len() == 1 {
        return _short(&phases[0], 28);
    }
    let head = buffers
        .first()
        .map(|b| b.lock().prompt.clone())
        .unwrap_or_default();
    let head = head
        .trim()
        .lines()
        .next()
        .unwrap_or_default()
        .trim_start_matches(['#', '*', '-', '—', ' ']);
    let words = head
        .split_whitespace()
        .take(4)
        .collect::<Vec<_>>()
        .join(" ");
    if words.is_empty() {
        "subagents".into()
    } else {
        _short(&words, 28)
    }
}
pub fn _follow_anchor(buffers: &[SharedBuffer]) -> usize {
    buffers
        .iter()
        .position(|b| !matches!(b.lock().status.as_str(), "done" | "error"))
        .unwrap_or(buffers.len().saturating_sub(1))
}
pub fn _detail_tail(b: &SubagentBuffer, inner: usize, limit: usize) -> Lines {
    if let Some(error) = b.error.as_ref().filter(|s| !s.is_empty()) {
        return _wrap_words(error.trim(), inner.saturating_sub(2), Some(limit))
            .into_iter()
            .map(|s| Line::styled(format!("  {s}"), style("error")))
            .collect();
    }
    let body = b
        .streaming_text
        .lines()
        .filter(|s| !s.trim().is_empty())
        .collect::<Vec<_>>();
    if !body.is_empty() {
        return body[body.len().saturating_sub(limit)..]
            .iter()
            .map(|s| {
                Line::styled(
                    format!(
                        "  {}",
                        s.chars().take(inner.saturating_sub(2)).collect::<String>()
                    ),
                    style("secondary"),
                )
            })
            .collect();
    }
    let mut lines = vec![];
    for event in &b.tool_events[b.tool_events.len().saturating_sub(limit)..] {
        let (mark, paint) = match event.status.as_str() {
            "done" => (cfg("subagent.done_emoji"), style("success")),
            "error" => (cfg("subagent.error_emoji"), style("error")),
            _ => (cfg("symbols.pending"), style("secondary")),
        };
        let cmd = if event.command.is_empty() {
            String::new()
        } else {
            format!(" {}", event.command.trim())
        };
        lines.push(Line::styled(
            format!("  {mark}{} {}{cmd}", event.emoji, event.tool_name)
                .chars()
                .take(inner)
                .collect::<String>(),
            paint,
        ));
    }
    if lines.is_empty() {
        lines.push(Line::styled(
            format!("  {}", tr("subagent.no_output")),
            style("secondary"),
        ));
    }
    lines
}

pub struct SubagentTracker {
    pub buffers: Vec<SharedBuffer>,
    pub seq: u64,
    pub name: String,
    pub phased: bool,
    pub run_control: Option<Arc<dyn SubagentControlPort>>,
    pub session: Option<SharedSession>,
    pub diagnostics: Option<Arc<dyn DiagnosticSink>>,
    pub row_keys: Vec<String>,
    pub running: bool,
    pub stopped: bool,
    pub refresh: Option<ChangeCallback>,
    last: Arc<Mutex<(f64, bool)>>,
    ticker: Option<tokio::task::JoinHandle<()>>,
}
impl Drop for SubagentTracker {
    fn drop(&mut self) {
        if let Some(task) = self.ticker.take() {
            task.abort()
        }
    }
}
impl SubagentTracker {
    pub fn new(
        buffers: Vec<SharedBuffer>,
        name: &str,
        phased: bool,
        session: Option<SharedSession>,
        diagnostics: Option<Arc<dyn DiagnosticSink>>,
        run_control: Option<Arc<dyn SubagentControlPort>>,
    ) -> Self {
        let name = if name.trim().is_empty() {
            _derive_run_name(&buffers)
        } else {
            name.trim().into()
        };
        Self {
            buffers,
            seq: RUN_SEQ.fetch_add(1, Ordering::Relaxed),
            name,
            phased,
            run_control,
            session,
            diagnostics,
            row_keys: vec![],
            running: false,
            stopped: false,
            refresh: None,
            last: Arc::new(Mutex::new((0., false))),
            ticker: None,
        }
    }
    pub fn _record_overlay_failure(&self, event_name: &str, error: &str) {
        if let Some(sink) = &self.diagnostics {
            sink.record(
                "debug",
                event_name,
                "Subagent overlay scheduling failed",
                json!({"error":error,"error_type":"RuntimeError"})
                    .as_object()
                    .unwrap(),
            )
        }
    }
    fn bind(&self, buffer: &SharedBuffer) {
        let Some(refresh) = self.refresh.clone() else {
            return;
        };
        let state = self.last.clone();
        buffer.lock().bind_change(Some(Arc::new(move || {
            let now = monotonic();
            let mut current = state.lock();
            if now - current.0 >= 0.3 {
                *current = (now, false);
                drop(current);
                refresh();
            } else {
                current.1 = true;
            }
        })));
    }
    pub fn start(&mut self) {
        self.running = true;
        if self.phased {
            self.row_keys.push(format!("subagent-{}", self.seq));
        }
        for buffer in &self.buffers {
            self.bind(buffer);
            if !self.phased {
                self.row_keys
                    .push(format!("subagent-{}-{}", self.seq, buffer.lock().index));
            }
        }
        if let (Some(refresh), Ok(handle)) =
            (self.refresh.clone(), tokio::runtime::Handle::try_current())
        {
            let state = self.last.clone();
            self.ticker = Some(handle.spawn(async move {
                loop {
                    tokio::time::sleep(Duration::from_millis(500)).await;
                    *state.lock() = (monotonic(), false);
                    refresh();
                }
            }))
        }
    }
    pub fn add_worker(&mut self, buffer: SharedBuffer) {
        self.bind(&buffer);
        if !self.phased {
            self.row_keys
                .push(format!("subagent-{}-{}", self.seq, buffer.lock().index));
        }
        self.buffers.push(buffer);
        if let Some(refresh) = &self.refresh {
            refresh()
        }
    }
    pub fn stop(&mut self, run_id: &str) -> Result<(), String> {
        if self.stopped {
            return Ok(());
        }
        if let Some(session) = &self.session {
            let buffers = self
                .buffers
                .iter()
                .map(|b| b.lock().to_dict())
                .collect::<Result<Vec<_>, _>>()?;
            let terminal = json!({"run_id":run_id,"name":self.name,"created_at":now(),"elapsed":self._total_elapsed(),"buffers":buffers});
            session
                .lock()
                .pending_subagent_runs
                .entry(run_id.into())
                .or_default()
                .insert("terminal".into(), terminal);
        }
        self.stopped = true;
        self.running = false;
        for b in &self.buffers {
            b.lock().bind_change(None);
        }
        if let Some(task) = self.ticker.take() {
            task.abort()
        }
        self.row_keys.clear();
        if let Some(refresh) = &self.refresh {
            refresh()
        }
        Ok(())
    }
    pub fn release_archived_buffers(&self, run_id: &str) -> Result<(), String> {
        let session = self.session.as_ref().ok_or("Missing session")?.lock();
        let run = session
            .subagent_runs
            .iter()
            .position(|r| r.get("run_id").and_then(Value::as_str) == Some(run_id))
            .ok_or("Missing archived subagent run")?;
        let items = session.subagent_runs[run]
            .get("buffers")
            .and_then(Value::as_array)
            .ok_or("Missing archived buffers")?;
        if items.len() != self.buffers.len() {
            return Err("Archived buffer count mismatch".into());
        }
        let references = (0..items.len())
            .map(|i| {
                session
                    .archived_buffers
                    .get(&(run, i))
                    .map(|m| m.reference.clone())
                    .ok_or("Missing immutable archive reference")
            })
            .collect::<Result<Vec<_>, _>>()?;
        drop(session);
        for (b, reference) in self.buffers.iter().zip(references) {
            b.lock().archive(reference)
        }
        Ok(())
    }
    pub fn cancel_all(&self) -> bool {
        if let Some(c) = &self.run_control {
            return c.request_cancel();
        }
        let mut cancelled = false;
        for b in &self.buffers {
            cancelled |= b.lock().request_cancel()
        }
        cancelled
    }
    pub fn _seen_phases(&self) -> Vec<String> {
        phases(&self.buffers)
    }
    pub fn phase_names(&self) -> Vec<String> {
        let names = self._seen_phases();
        if names.is_empty() {
            vec!["Agents".into()]
        } else {
            names
        }
    }
    pub fn phase_buffers(&self, phase: &str) -> Vec<SharedBuffer> {
        if self._seen_phases().is_empty() {
            return self.buffers.clone();
        }
        self.buffers
            .iter()
            .filter(|b| b.lock().phase == phase)
            .cloned()
            .collect()
    }
    pub fn active_phase(&self) -> String {
        let names = self.phase_names();
        for phase in &names {
            if self
                .phase_buffers(phase)
                .iter()
                .any(|b| !matches!(b.lock().status.as_str(), "done" | "error"))
            {
                return phase.clone();
            }
        }
        names.last().unwrap().clone()
    }
    pub fn _total_elapsed(&self) -> f64 {
        let Some(start) = self
            .buffers
            .iter()
            .filter_map(|b| b.lock().activity_start_time)
            .reduce(f64::min)
        else {
            return 0.;
        };
        let finished = self
            .buffers
            .iter()
            .all(|b| matches!(b.lock().status.as_str(), "done" | "error"));
        let end = if finished {
            self.buffers
                .iter()
                .filter_map(|b| b.lock().activity_end_time)
                .reduce(f64::max)
                .unwrap_or_else(monotonic)
        } else {
            monotonic()
        };
        (end - start).max(0.)
    }
    pub fn _fmt_clock(secs: f64) -> String {
        format_duration(secs, false, false)
    }
    fn counts(&self) -> (usize, usize, usize) {
        let (mut done, mut failed, mut queued) = (0, 0, 0);
        for b in &self.buffers {
            match b.lock().status.as_str() {
                "done" => done += 1,
                "error" => failed += 1,
                "queued" => queued += 1,
                _ => {}
            }
        }
        (done, failed, queued)
    }
    pub fn row_label(&self) -> String {
        let (done, failed, queued) = self.counts();
        let mut parts = vec![
            format!("{} {}", cfg("subagent.header_emoji"), self.name),
            tr_args(
                "subagent.agents_n",
                json!({"done":done+failed,"total":self.buffers.len()}),
            ),
        ];
        let phases = self._seen_phases();
        if !phases.is_empty() {
            let active = self.active_phase();
            let index = phases.iter().position(|x| x == &active).unwrap_or(0) + 1;
            parts.push(tr_args(
                "subagent.phase_n",
                json!({"i":index,"n":phases.len()}),
            ));
        }
        if failed > 0 {
            parts.push(format!("{}{failed}", cfg("symbols.error")))
        }
        if queued > 0 {
            parts.push(tr_args("subagent.queued_n", json!({"n":queued})))
        }
        clip_visible(
            &parts.join(&cfg("symbols.separator")),
            _w().saturating_sub(4).max(12),
            "…",
        )
    }
    pub fn agent_row_label(&self, buffer: &SubagentBuffer) -> String {
        Self::worker_label(buffer)
    }
    pub fn worker_label(buffer: &SubagentBuffer) -> String {
        let render = SubagentRenderer::new(buffer);
        let sep = cfg("symbols.separator");
        let metrics = format!(
            "{}{sep}{}{sep}{}{}{sep}{}",
            render.state_label(),
            render.token_metrics(),
            buffer.tool_calls,
            cfg("subagent.tools_emoji"),
            Self::_fmt_clock(buffer.elapsed())
        );
        let mut left = format!(
            "{} {} {}",
            render.status_glyph().0,
            cfg("subagent.header_emoji"),
            render.name()
        );
        for part in [&buffer.role, &buffer.model_label] {
            if !part.is_empty() {
                left.push_str(&sep);
                left.push_str(part);
            }
        }
        let left = _short(
            &left,
            _w().saturating_sub(visible_width(&metrics) + 7).max(12),
        );
        format!("{left}  {metrics}")
    }
    fn page_range(start: usize, end: usize, total: usize) -> Line<'static> {
        Line::styled(
            tr_args(
                "subagent.page_range",
                json!({"start":start+1,"end":end,"total":total}),
            ),
            style("secondary"),
        )
    }
    fn selected(mut row: Line<'static>, width: usize) -> Line<'static> {
        let pad = width.saturating_sub(visible_width(&row.to_string()));
        if pad > 0 {
            row.push_span(Span::raw(" ".repeat(pad)))
        }
        if let Some(color) = style("bg_select").fg {
            row.style = row.style.bg(color)
        } else {
            row.style = row.style.add_modifier(ratatui::style::Modifier::REVERSED)
        }
        row
    }
    fn phase_panel(
        &self,
        phases: &[String],
        active: &str,
        shown: &str,
        width: usize,
        cursor: bool,
        budget: usize,
    ) -> Lines {
        let inner = width.saturating_sub(4);
        let anchor = phases.iter().position(|p| p == shown).unwrap_or_default();
        let (start, end) = _viewport(phases.len(), budget, anchor);
        let mut lines = Vec::new();
        if start > 0 && end == phases.len() {
            lines.push(Self::page_range(start, end, phases.len()))
        }
        for (index, phase) in phases.iter().enumerate().take(end).skip(start) {
            let workers = self.phase_buffers(phase);
            let done = workers
                .iter()
                .filter(|b| matches!(b.lock().status.as_str(), "done" | "error"))
                .count();
            let (marker, mark, paint) =
                if !workers.is_empty() && done == workers.len() && phase != active {
                    (
                        format!("{} ", cfg("subagent.done_emoji")),
                        strong("success"),
                        style("success"),
                    )
                } else if phase == active {
                    (
                        format!("{} ", cfg("symbols.phase_active")),
                        strong("accent"),
                        strong("accent"),
                    )
                } else {
                    ("  ".into(), style("secondary"), style("secondary"))
                };
            let count = format!("{done}/{}", workers.len());
            let prefix = format!("{marker}{}. ", index + 1);
            let name_size = inner
                .saturating_sub(visible_width(&prefix) + count.len() + 1)
                .max(3);
            let name = clip_visible(phase, name_size, "…");
            let gap = inner
                .saturating_sub(visible_width(&prefix) + visible_width(&name) + count.len())
                .max(1);
            let row = Line::from(vec![
                Span::styled(prefix, mark),
                Span::styled(name, paint),
                Span::raw(" ".repeat(gap)),
                Span::styled(count, style("secondary")),
            ]);
            lines.push(if cursor && phase == shown {
                Self::selected(row, inner)
            } else {
                row
            });
        }
        if end < phases.len() {
            lines.push(Self::page_range(start, end, phases.len()))
        }
        super::subagent_overlays::panel_with_padding(
            &tr("subagent.phases_title"),
            "",
            lines.clone(),
            width,
            lines.len() + 2,
            "subagent",
            ratatui::widgets::Padding::horizontal(1),
        )
    }
    fn agents_panel(
        &self,
        shown: &str,
        buffers: &[SharedBuffer],
        width: usize,
        selected: Option<usize>,
        budget: usize,
    ) -> Lines {
        let done = buffers
            .iter()
            .filter(|b| matches!(b.lock().status.as_str(), "done" | "error"))
            .count();
        let inner = width.saturating_sub(4).max(20);
        let (start, end) = _viewport(
            buffers.len(),
            budget,
            selected.unwrap_or_else(|| _follow_anchor(buffers)),
        );
        let mut lines = Vec::new();
        if start > 0 && end == buffers.len() {
            lines.push(Self::page_range(start, end, buffers.len()))
        }
        for (index, buffer) in buffers.iter().enumerate().take(end).skip(start) {
            let line = SubagentRenderer::new(&buffer.lock()).render_agent_row(inner);
            lines.push(if selected == Some(index) {
                Self::selected(line, inner)
            } else {
                line
            });
        }
        if lines.is_empty() {
            lines.push(Line::styled(tr("subagent.no_agents"), style("secondary")))
        } else if end < buffers.len() {
            lines.push(Self::page_range(start, end, buffers.len()))
        }
        let budget = lines.len() + 2;
        super::subagent_overlays::panel_with_padding(
            &format!("{shown} {done}/{}", buffers.len()),
            "",
            lines,
            width,
            budget,
            "accent",
            ratatui::widgets::Padding::horizontal(1),
        )
    }
    pub fn render_view(&self, width: usize) -> Result<Lines, String> {
        self.render_view_with(width, None, None, 0, false, false, "agents")
    }
    #[allow(clippy::too_many_arguments)]
    pub fn render_view_with(
        &self,
        width: usize,
        phase: Option<&str>,
        selected: Option<usize>,
        rows_budget: usize,
        detail: bool,
        expanded: bool,
        focus: &str,
    ) -> Result<Lines, String> {
        let width = if width > 0 { width.min(_w()) } else { _w() };
        let total = self.buffers.len();
        let (done, failed, _) = self.counts();
        let phases = self.phase_names();
        let active = self.active_phase();
        let shown = phase
            .filter(|phase| phases.iter().any(|p| p == phase))
            .unwrap_or(&active);
        let mut header = Line::from(vec![
            Span::raw("  "),
            Span::styled(tr("subagent.panel_title"), strong("subagent")),
        ]);
        let sep = cfg("symbols.separator");
        if !self.name.is_empty() {
            header.push_span(Span::styled(format!("{sep}{}", self.name), style("accent")))
        }
        let right = format!(
            "{}{sep}{}",
            tr_args(
                "subagent.agents_n",
                json!({"done":done+failed,"total":total})
            ),
            Self::_fmt_clock(self._total_elapsed())
        );
        let gap = width
            .saturating_sub(visible_width(&header.to_string()) + visible_width(&right))
            .max(1);
        header.push_span(Span::raw(" ".repeat(gap)));
        header.push_span(Span::styled(right, style("secondary")));
        let frame_width = width.saturating_sub(4).max(40);
        let left_width = (frame_width * 22 / 100).max(18);
        let right_width = frame_width.saturating_sub(left_width + 3).max(28);
        let left = self.phase_panel(
            &phases,
            &active,
            shown,
            left_width,
            selected.is_some() && focus == "phases",
            rows_budget,
        );
        let workers = self.phase_buffers(shown);
        let right = self.agents_panel(
            shown,
            &workers,
            right_width,
            if focus == "agents" { selected } else { None },
            rows_budget,
        );
        let height = left.len().max(right.len());
        let mut combined = Vec::with_capacity(height);
        for i in 0..height {
            let mut line = left
                .get(i)
                .cloned()
                .unwrap_or_else(|| Line::raw(" ".repeat(left_width)));
            line.push_span(Span::raw(" "));
            if let Some(row) = right.get(i) {
                line.spans.extend(row.spans.clone())
            }
            combined.push(line);
        }
        let mut lines = vec![header];
        lines.extend(super::subagent_overlays::panel_with_padding(
            "",
            "",
            combined,
            width,
            height + 2,
            "accent",
            ratatui::widgets::Padding::default(),
        ));
        if detail && !workers.is_empty() {
            let index = selected.unwrap_or_default().min(workers.len() - 1);
            let worker = workers[index].lock();
            let materialized = worker.materialize()?;
            let inner = width.saturating_sub(6).max(20);
            let mut body = SubagentRenderer::new(&materialized).render_block(inner);
            if expanded {
                body.extend(_detail_tail(&materialized, inner, 8))
            }
            let role = match materialized.status.as_str() {
                "error" => "error",
                "done" => "success",
                _ => "subagent",
            };
            let height = body.len() + 2;
            lines.extend(super::subagent_overlays::panel_with_padding(
                "",
                "",
                body,
                width,
                height,
                role,
                ratatui::widgets::Padding::horizontal(1),
            ));
        }
        Ok(lines)
    }
    pub fn render_summary(&self) -> Lines {
        let (done, failed, _) = self.counts();
        let (glyph, paint) = if failed > 0 {
            (cfg("subagent.error_emoji"), strong("error"))
        } else {
            (cfg("subagent.done_emoji"), strong("success"))
        };
        let sep = cfg("symbols.separator");
        let mut header = Line::styled(format!("{glyph} {}", tr("subagent.panel_title")), paint);
        header.push_span(Span::styled(
            format!(
                "{sep}{}{sep}{}",
                self.name,
                tr_args(
                    "subagent.done_n",
                    json!({"done":done,"total":self.buffers.len()})
                )
            ),
            style("secondary"),
        ));
        if failed > 0 {
            header.push_span(Span::styled(
                format!("{sep}{}", tr_args("subagent.failed_n", json!({"n":failed}))),
                style("error"),
            ));
        }
        header.push_span(Span::styled(
            format!("{sep}{}", Self::_fmt_clock(self._total_elapsed())),
            style("secondary"),
        ));
        let mut rows = vec![header];
        for buffer in self.buffers.iter().take(4) {
            rows.push(Line::styled(
                format!(
                    "  {} {}",
                    cfg("symbols.summary_prefix").trim_end(),
                    self.agent_row_label(&buffer.lock())
                ),
                style("dim_text"),
            ));
        }
        if self.buffers.len() > 4 {
            rows.push(Line::styled(
                format!(
                    "   {} +{}",
                    cfg("symbols.ellipsis"),
                    tr_args("subagent.agents_count", json!({"n":self.buffers.len()-4}))
                ),
                style("secondary"),
            ));
        }
        rows
    }
    pub fn open_table(&self) -> SwarmOverlay {
        SwarmOverlay::new(self)
    }
    pub fn open_agent(&self, buffer: SharedBuffer) -> AgentOverlay {
        AgentOverlay::new(buffer)
    }
}

pub struct AgentOverlay {
    pub buffer: SharedBuffer,
    pub follow: bool,
    pub offset: usize,
    pub total: usize,
    pub page: usize,
    pub closed: bool,
    cache: ExecutionLineCache,
}
impl AgentOverlay {
    pub fn new(buffer: SharedBuffer) -> Self {
        Self {
            buffer,
            follow: true,
            offset: 0,
            total: 0,
            page: 1,
            closed: false,
            cache: ExecutionLineCache::new(),
        }
    }
    #[doc(hidden)]
    pub fn cached_execution(&self) -> &ExecutionLineCache {
        &self.cache
    }
    pub fn version(&self) -> (u64, usize, bool) {
        (self.buffer.lock().revision, self.offset, self.follow)
    }
    pub fn version_at(&self, running: bool, wall_time: f64) -> (u64, usize, bool, u64) {
        let buffer = self.buffer.lock();
        let tick = if running && !matches!(buffer.status.as_str(), "done" | "error") {
            wall_time as u64
        } else {
            0
        };
        (buffer.revision, self.offset, self.follow, tick)
    }
    pub fn render(&mut self, width: usize, budget: usize) -> Result<Lines, String> {
        let buffer = self.buffer.lock();
        let inner = width.saturating_sub(6).max(20);
        let lines =
            self.cache
                .render_with(&buffer, inner, false, _wrap_preserve, _full_argument_lines)?;
        self.total = lines.len();
        self.page = budget.saturating_sub(4).max(1);
        let bottom = self.total.saturating_sub(self.page);
        self.offset = if self.follow {
            bottom
        } else {
            self.offset.min(bottom)
        };
        let mut visible = lines
            .iter()
            .skip(self.offset)
            .take(self.page)
            .cloned()
            .collect::<Lines>();
        visible.resize(self.page, Line::default());
        let renderer = SubagentRenderer::new(&buffer);
        let (glyph, _) = renderer.status_glyph();
        let name = if buffer.label.is_empty() {
            tr_args("subagent.short_n", json!({"n":buffer.index+1}))
        } else {
            buffer.label.clone()
        };
        let sep = cfg("symbols.separator");
        let mut title = format!("{glyph} {} {name}", cfg("subagent.header_emoji"));
        for field in [&buffer.role, &buffer.model_label] {
            if !field.is_empty() {
                title.push_str(&sep);
                title.push_str(field);
            }
        }
        let metrics = format!(
            "{}{sep}{}{}{sep}{}",
            renderer.token_metrics(),
            buffer.tool_calls,
            cfg("subagent.tools_emoji"),
            SubagentTracker::_fmt_clock(buffer.elapsed())
        );
        let role = match buffer.status.as_str() {
            "error" => "error",
            "done" => "success",
            _ => "subagent",
        };
        Ok(super::subagent_overlays::tasks_panel(
            &title, &metrics, visible, width, budget, role,
        ))
    }
    pub fn handle_key(&mut self, key: &str) -> bool {
        match key {
            "escape" | "c-c" | "q" | "Q" => self.closed = true,
            "c-x" => {
                self.buffer.lock().request_cancel();
            }
            "up" | "k" | "c-p" => {
                self.follow = false;
                self.offset = self.offset.saturating_sub(1);
            }
            "down" | "j" | "c-n" => {
                self.offset += 1;
                if self.offset >= self.total.saturating_sub(self.page) {
                    self.follow = true
                }
            }
            "pageup" => {
                self.follow = false;
                self.offset = self.offset.saturating_sub(self.page);
            }
            "pagedown" => self.offset += self.page,
            "home" => {
                self.follow = false;
                self.offset = 0;
            }
            "end" => self.follow = true,
            _ => {}
        }
        true
    }
}
pub struct SwarmOverlay {
    pub phase_idx: usize,
    pub sel: usize,
    pub expanded: bool,
    pub focus: String,
    pub page: usize,
    pub closed: bool,
    pub agent: Option<AgentOverlay>,
}
impl SwarmOverlay {
    pub fn new(tracker: &SubagentTracker) -> Self {
        let active = tracker.active_phase();
        let phase_idx = tracker
            .phase_names()
            .iter()
            .position(|x| x == &active)
            .unwrap_or(0);
        Self {
            phase_idx,
            sel: 0,
            expanded: false,
            focus: "agents".into(),
            page: 1,
            closed: false,
            agent: None,
        }
    }
    pub fn phase(&self, tracker: &SubagentTracker) -> String {
        let phases = tracker.phase_names();
        phases[self.phase_idx.min(phases.len() - 1)].clone()
    }
    pub fn visible(&self, tracker: &SubagentTracker) -> Vec<SharedBuffer> {
        tracker.phase_buffers(&self.phase(tracker))
    }
    pub fn version(&self, tracker: &SubagentTracker) -> Value {
        self.version_at(tracker, now())
    }
    pub fn version_at(&self, tracker: &SubagentTracker, wall_time: f64) -> Value {
        let tick = if tracker.running { wall_time as u64 } else { 0 };
        let visible = self.visible(tracker);
        let detail = visible
            .get(self.sel.min(visible.len().saturating_sub(1)))
            .map(|b| b.lock().revision);
        let rows = tracker
            .buffers
            .iter()
            .map(|shared| {
                let identity = Arc::as_ptr(shared) as usize;
                let b = shared.lock();
                json!([identity, b.phase, b.status, b.total_tokens, b.tool_calls])
            })
            .collect::<Vec<_>>();
        json!([
            self.phase_idx,
            self.sel,
            self.expanded,
            self.focus,
            rows,
            detail,
            self.agent
                .as_ref()
                .map(|agent| agent.version_at(tracker.running, wall_time)),
            tick
        ])
    }
    pub fn layout(&self, tracker: &SubagentTracker, available: usize) -> (usize, bool) {
        let available = available.saturating_sub(2).max(3);
        let visible = self.visible(tracker);
        let expand = if self.expanded && !visible.is_empty() {
            _detail_tail(
                &visible[self.sel.min(visible.len() - 1)].lock(),
                _w().saturating_sub(6).max(20),
                8,
            )
            .len()
        } else {
            0
        };
        let budget = available.saturating_sub(13 + expand);
        if budget >= 3 {
            (budget, true)
        } else {
            (available.saturating_sub(7).max(2), false)
        }
    }
    pub fn render(
        &mut self,
        tracker: &SubagentTracker,
        width: usize,
        available: usize,
    ) -> Result<Lines, String> {
        if let Some(agent) = self.agent.as_mut().filter(|a| !a.closed) {
            return agent.render(width, available);
        }
        let visible = self.visible(tracker);
        self.sel = self.sel.min(visible.len().saturating_sub(1));
        let (budget, detail) = self.layout(tracker, available);
        self.page = budget;
        let phase = self.phase(tracker);
        let mut lines = tracker.render_view_with(
            width,
            Some(&phase),
            Some(self.sel),
            budget,
            detail,
            self.expanded,
            &self.focus,
        )?;
        lines.truncate(available);
        Ok(lines)
    }
    fn switch_phase(&mut self, tracker: &SubagentTracker, delta: isize) {
        let count = tracker.phase_names().len() as isize;
        if count > 0 {
            self.phase_idx = (self.phase_idx as isize + delta).rem_euclid(count) as usize;
            self.sel = 0;
        }
    }
    pub fn handle_key(&mut self, tracker: &SubagentTracker, key: &str) -> bool {
        if let Some(agent) = self.agent.as_mut().filter(|a| !a.closed) {
            return agent.handle_key(key);
        }
        let visible = self.visible(tracker);
        let total = visible.len();
        let agents = self.focus == "agents";
        match key {
            "escape" | "c-c" | "q" | "Q" => self.closed = true,
            "c-x" if agents && total > 0 => {
                visible[self.sel.min(total - 1)].lock().request_cancel();
            }
            "up" | "k" | "c-p" => {
                if !agents {
                    self.switch_phase(tracker, -1)
                } else if total > 0 {
                    self.sel = (self.sel + total - 1) % total
                }
            }
            "down" | "j" | "c-n" => {
                if !agents {
                    self.switch_phase(tracker, 1)
                } else if total > 0 {
                    self.sel = (self.sel + 1) % total
                }
            }
            "left" | "h" => self.focus = "phases".into(),
            "right" | "l" => self.focus = "agents".into(),
            "tab" => self.focus = if agents { "phases" } else { "agents" }.into(),
            "pageup" => self.sel = self.sel.saturating_sub(self.page),
            "pagedown" => self.sel = (self.sel + self.page).min(total.saturating_sub(1)),
            "home" => self.sel = 0,
            "end" => self.sel = total.saturating_sub(1),
            "enter" => {
                if !agents {
                    self.focus = "agents".into()
                } else if total > 0 {
                    self.agent = Some(AgentOverlay::new(visible[self.sel.min(total - 1)].clone()));
                }
            }
            _ => {}
        }
        true
    }
}

/// A live worker and the swarm table use the same keyboard, redraw and viewport
/// contract as the other shell overlays. Only the active overlay holds a worker.
enum ActivityTarget {
    Worker(AgentOverlay),
    Swarm {
        tracker: Arc<Mutex<SubagentTracker>>,
        overlay: SwarmOverlay,
    },
}
pub struct LiveActivityOverlay {
    target: Mutex<ActivityTarget>,
    budget: std::cell::Cell<usize>,
    previous: Option<Value>,
    hint: String,
}
/// Send to the UI owner without requiring a Tokio runtime on the calling thread.
pub fn enqueue_activity_overlay(
    updates: &tokio::sync::mpsc::WeakUnboundedSender<super::super::shell::ShellUpdate>,
    overlay: LiveActivityOverlay,
    diagnostics: Option<&dyn DiagnosticSink>,
    table: bool,
) -> bool {
    let accepted = updates.upgrade().is_some_and(|owner| {
        owner
            .send(super::super::shell::ShellUpdate::ActivityOverlay(Box::new(
                overlay,
            )))
            .is_ok()
    });
    if !accepted {
        if let Some(diagnostics) = diagnostics {
            diagnostics.record(
                "debug",
                if table { "ui.subagents.table_schedule_failed" } else { "ui.subagents.agent_schedule_failed" },
                "Subagent overlay scheduling failed",
                json!({"error":"terminal overlay receiver already closed","error_type":"RuntimeError"}).as_object().unwrap(),
            );
        }
    }
    accepted
}

impl LiveActivityOverlay {
    pub fn worker(buffer: SharedBuffer) -> Self {
        Self::new(ActivityTarget::Worker(AgentOverlay::new(buffer)))
    }
    pub fn swarm(
        source: &super::projection_context::SharedProjection,
        run_id: &str,
    ) -> Option<Self> {
        let state = source.lock();
        let (tracker, _, _) = state.subagents.get(run_id)?;
        let overlay = tracker.lock().open_table();
        Some(Self::new(ActivityTarget::Swarm {
            tracker: tracker.clone(),
            overlay,
        }))
    }
    fn new(target: ActivityTarget) -> Self {
        let mut value = Self {
            target: Mutex::new(target),
            budget: std::cell::Cell::new(10),
            previous: None,
            hint: String::new(),
        };
        value.update_hint();
        value
    }
    fn version_at(&self, wall_time: f64) -> Value {
        match &*self.target.lock() {
            ActivityTarget::Worker(overlay) => json!(overlay.version_at(true, wall_time)),
            ActivityTarget::Swarm { tracker, overlay } => {
                overlay.version_at(&tracker.lock(), wall_time)
            }
        }
    }

    /// The shell already owns a wake timer. On its ticks, redraw at the
    /// next wall-clock second boundary or when the visible version changes.
    pub fn tick_at(&mut self, wall_time: f64) -> bool {
        let current = Some(self.version_at(wall_time));
        let changed = current != self.previous;
        self.previous = current;
        changed
    }

    fn update_hint(&mut self) {
        let detail = [
            "subagent.hint_scroll",
            "subagent.hint_page",
            "subagent.hint_follow",
            "subagent.hint_back",
        ];
        let swarm = [
            "subagent.hint_column",
            "subagent.hint_move",
            "subagent.hint_page",
            "subagent.hint_details",
            "subagent.hint_back",
        ];
        let phase = [
            "subagent.hint_column",
            "subagent.hint_move",
            "subagent.hint_back",
        ];
        let keys: &[&str] = match self.target.get_mut() {
            ActivityTarget::Worker(_) => &detail,
            ActivityTarget::Swarm { overlay, .. }
                if overlay.agent.as_ref().is_some_and(|view| !view.closed) =>
            {
                &detail
            }
            ActivityTarget::Swarm { overlay, .. } if overlay.focus == "agents" => &swarm,
            _ => &phase,
        };
        self.hint = keys
            .iter()
            .map(|key| tr(key))
            .collect::<Vec<_>>()
            .join(&cfg("symbols.separator"));
    }
}
impl super::super::overlay::Overlay for LiveActivityOverlay {
    fn properties(&self) -> super::super::overlay::OverlayProperties {
        super::super::overlay::OverlayProperties {
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.budget.set(rows.saturating_sub(3).max(3))
    }
    fn render(&self, width: u16) -> super::super::rendering::Renderable<'_> {
        let budget = self.budget.get();
        let render = match &mut *self.target.lock() {
            ActivityTarget::Worker(overlay) => overlay.render(width as usize, budget),
            ActivityTarget::Swarm { tracker, overlay } => {
                overlay.render(&tracker.lock(), width as usize, budget)
            }
        };
        let lines = render.unwrap_or_else(|error| vec![Line::styled(error, style("error"))]);
        super::super::rendering::Renderable::Styled(ratatui::text::Text::from(lines))
    }
    fn handle_key(&mut self, key: &str, _: Option<&crossterm::event::Event>) -> bool {
        let handled = match self.target.get_mut() {
            ActivityTarget::Worker(overlay) => overlay.handle_key(key),
            ActivityTarget::Swarm { tracker, overlay } => overlay.handle_key(&tracker.lock(), key),
        };
        self.update_hint();
        handled
    }
    fn version(&self) -> Option<Value> {
        Some(self.version_at(now()))
    }
    fn hint(&self) -> &str {
        &self.hint
    }
    fn tick(&mut self, _: std::time::Instant) -> bool {
        self.tick_at(now())
    }
    fn is_finished(&self) -> bool {
        match &*self.target.lock() {
            ActivityTarget::Worker(overlay) => overlay.closed,
            ActivityTarget::Swarm { overlay, .. } => overlay.closed,
        }
    }
}
