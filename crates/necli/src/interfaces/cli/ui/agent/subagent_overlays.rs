//! Restore archived execution logs without keeping other workers' histories alive.
use super::{
    super::{
        configuration::legacy_read::{current_ui_settings, use_ui_settings},
        overlay::{Overlay, OverlayProperties},
        rendering::Renderable,
        text_layout::{clip_visible, rich_wrapped_line, visible_width},
    },
    subagent_read_model::{ChangeCallback, SubagentBuffer},
    subagent_renderer::ExecutionLineCache,
    subagent_view::{_full_argument_lines, _term_rows, _wrap_preserve},
    working_view::{cfg, style, tr, tr_args},
};
use crate::{
    application::sessions::service::SharedSession,
    core::models::archive::{ArchiveReference, PayloadMapping},
};
use crossterm::event::Event;
use parking_lot::Mutex;
use ratatui::{
    buffer::Buffer,
    layout::Rect,
    text::{Line, Span, Text},
    widgets::{Block, BorderType, Padding, Paragraph, Widget},
};
use serde_json::{json, Value};
use std::{sync::Arc, time::Instant};
use tokio::{runtime::Handle, task::JoinHandle};

type Lines = Vec<Line<'static>>;
pub type RenderExecution =
    Arc<dyn Fn(&SubagentBuffer, usize, bool) -> Result<Lines, String> + Send + Sync>;

/// The same formatter and argument wrapping as the live execution overlay.
pub fn render_execution(
    buffer: &SubagentBuffer,
    width: usize,
    full: bool,
) -> Result<Lines, String> {
    let mut cache = ExecutionLineCache::new();
    Ok(cache
        .render_with(buffer, width, full, _wrap_preserve, _full_argument_lines)?
        .to_vec())
}

#[derive(Clone, PartialEq)]
struct BufferKey {
    run: usize,
    agent: usize,
    data: usize,
    archive: Option<ArchiveReference>,
}

#[derive(Clone, PartialEq)]
struct LinesKey {
    buffer: BufferKey,
    width: usize,
    settings: usize,
    theme: Value,
}

#[derive(Default)]
struct Selection {
    run: usize,
    agent: usize,
    offset: usize,
    page: usize,
    total: usize,
    buffer_key: Option<BufferKey>,
    buffer: Option<Arc<SubagentBuffer>>,
    lines_key: Option<LinesKey>,
    lines: Arc<Lines>,
    prepare_task: Option<JoinHandle<()>>,
    pending: Option<LinesKey>,
    load_revision: u64,
    load_error: String,
}
impl Selection {
    fn cancel(&mut self) {
        if let Some(task) = self.prepare_task.take() {
            task.abort()
        }
        self.pending = None;
    }
    fn release(&mut self) {
        self.cancel();
        self.buffer = None;
        self.buffer_key = None;
        self.lines = Arc::default();
        self.lines_key = None;
        self.load_error.clear();
    }
    fn store(&mut self, key: LinesKey, result: Result<Lines, String>) {
        match result {
            Ok(lines) => {
                self.lines = Arc::new(lines);
                self.load_error.clear()
            }
            Err(error) => {
                self.lines = Arc::default();
                self.load_error = error
            }
        }
        self.lines_key = Some(key);
    }
}

pub struct TasksOverlay {
    pub session: SharedSession,
    pub render_execution: RenderExecution,
    pub invalidate: Option<ChangeCallback>,
    pub budget: Option<usize>,
    state: Arc<Mutex<Selection>>,
    hint: String,
    closed: bool,
    observed_revision: u64,
}

impl TasksOverlay {
    pub fn new(session: SharedSession, render_execution: RenderExecution) -> Self {
        let hint = [
            "tasks.hint_runs",
            "tasks.hint_agents",
            "tasks.hint_scroll",
            "tasks.hint_edges",
            "tasks.hint_close",
        ]
        .into_iter()
        .map(tr)
        .collect::<Vec<_>>()
        .join(&cfg("symbols.separator"));
        Self {
            session,
            render_execution,
            invalidate: None,
            budget: None,
            state: Arc::new(Mutex::new(Selection {
                page: 1,
                ..Default::default()
            })),
            hint,
            closed: false,
            observed_revision: 0,
        }
    }
    pub fn from_session(session: SharedSession) -> Self {
        Self::new(session, Arc::new(render_execution))
    }
    pub fn buffer(&self) -> Option<Arc<SubagentBuffer>> {
        self.state.lock().buffer.clone()
    }
    pub fn lines(&self) -> Arc<Lines> {
        self.state.lock().lines.clone()
    }
    pub fn version(&self) -> (usize, usize, usize, u64) {
        let s = self.state.lock();
        (s.run, s.agent, s.offset, s.load_revision)
    }
    pub fn _source_buffers(&self) -> usize {
        let run = self.state.lock().run;
        self.session
            .lock()
            .subagent_runs
            .get(run)
            .and_then(|r| r.get("buffers"))
            .and_then(Value::as_array)
            .map_or(0, Vec::len)
    }
    fn selected(&self, s: &mut Selection) -> Result<(usize, String, usize), String> {
        let (runs, name, count, new) = {
            let session = self.session.lock();
            let runs = session.subagent_runs.len();
            s.run = s.run.min(runs.saturating_sub(1));
            let Some(run) = session.subagent_runs.get(s.run) else {
                s.release();
                return Ok((0, String::new(), 0));
            };
            let name = run
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("subagents")
                .to_owned();
            let Some(buffers) = run
                .get("buffers")
                .and_then(Value::as_array)
                .filter(|b| !b.is_empty())
            else {
                s.release();
                return Ok((runs, name, 0));
            };
            s.agent = s.agent.min(buffers.len() - 1);
            let data = &buffers[s.agent];
            let archive = session.archived_buffers.get(&(s.run, s.agent));
            let key = BufferKey {
                run: run as *const _ as usize,
                agent: s.agent,
                data: data as *const _ as usize,
                archive: archive.map(|a| a.reference.clone()),
            };
            let change = if s.buffer_key.as_ref() == Some(&key) {
                None
            } else {
                let source = match archive {
                    Some(record) => PayloadMapping::Archived(record.clone()),
                    None => PayloadMapping::Resident(
                        data.as_object()
                            .ok_or("invalid archived worker buffer")?
                            .clone(),
                    ),
                };
                Some((key, source))
            };
            (runs, name, buffers.len(), change)
        };
        // Reading from the repository must not hold the session lock.
        if let Some((key, source)) = new {
            s.release();
            s.buffer = Some(Arc::new(SubagentBuffer::from_dict(&source.materialize()?)?));
            s.buffer_key = Some(key);
        }
        Ok((runs, name, count))
    }
    pub fn _release_selection(&self) {
        self.state.lock().release()
    }
    fn prepare_in_background(
        &self,
        s: &mut Selection,
        key: LinesKey,
        buffer: Arc<SubagentBuffer>,
    ) -> bool {
        let Ok(runtime) = Handle::try_current() else {
            return false;
        };
        if s.pending.as_ref() == Some(&key) {
            return true;
        }
        s.cancel();
        s.pending = Some(key.clone());
        let width = key.width.saturating_sub(6).max(20);
        let settings = current_ui_settings();
        let format = self.render_execution.clone();
        let state = Arc::downgrade(&self.state);
        let invalidate = self.invalidate.clone();
        s.prepare_task = Some(runtime.spawn(async move {
            let rendered = tokio::task::spawn_blocking(move || {
                use_ui_settings(settings, || format(&buffer, width, false))
            })
            .await
            .map_err(|error| error.to_string())
            .and_then(|v| v);
            let Some(state) = state.upgrade() else { return };
            let mut s = state.lock();
            if s.pending.as_ref() != Some(&key) {
                return;
            }
            s.store(key, rendered);
            s.pending = None;
            s.prepare_task = None;
            s.load_revision = s.load_revision.wrapping_add(1);
            drop(s);
            if let Some(invalidate) = invalidate {
                invalidate()
            }
        }));
        true
    }
    /// Wait for the in-flight formatter, if any, without holding the UI mutex.
    pub async fn wait_for_preparation(&self) {
        let task = self.state.lock().prepare_task.take();
        if let Some(task) = task {
            let _ = task.await;
        }
    }
    pub fn finish(&mut self) {
        self._release_selection();
        self.closed = true
    }
    pub fn render_page(&self, width: usize, budget: usize) -> Result<Lines, String> {
        let mut s = self.state.lock();
        let (runs, name, count) = self.selected(&mut s)?;
        if runs == 0 {
            return Ok(tasks_panel(
                &tr("tasks.title"),
                "",
                vec![Line::raw(tr("tasks.empty"))],
                width,
                budget,
                "accent",
            ));
        }
        let mut lines: Arc<Lines> = Arc::default();
        let mut agent_name = String::new();
        if let Some(buffer) = s.buffer.clone() {
            let settings = current_ui_settings();
            let key = LinesKey {
                buffer: s.buffer_key.clone().expect("selected buffer"),
                width,
                settings: Arc::as_ptr(&settings) as *const () as usize,
                theme: settings.get("appearance_revision", Value::Null),
            };
            let loading = s.lines_key.as_ref() != Some(&key)
                && self.prepare_in_background(&mut s, key.clone(), buffer.clone());
            if loading {
                lines = Arc::new(vec![Line::raw(tr("tasks.loading"))])
            } else {
                if s.lines_key.as_ref() != Some(&key) {
                    s.cancel();
                    s.store(
                        key,
                        (self.render_execution)(&buffer, width.saturating_sub(6).max(20), false),
                    );
                }
                lines = if s.load_error.is_empty() {
                    s.lines.clone()
                } else {
                    Arc::new(vec![Line::styled(s.load_error.clone(), style("error"))])
                };
            }
            agent_name = if buffer.label.is_empty() {
                tr_args("subagent.short_n", json!({"n":buffer.index+1}))
            } else {
                buffer.label.clone()
            };
        }
        s.total = lines.len();
        s.page = budget.saturating_sub(4).max(1);
        s.offset = s.offset.min(s.total.saturating_sub(s.page));
        let mut visible = lines
            .iter()
            .skip(s.offset)
            .take(s.page)
            .cloned()
            .collect::<Lines>();
        visible.resize(s.page, Line::default());
        let sep = cfg("symbols.separator");
        let title = format!(" {}{sep}{name}{sep}{agent_name}", tr("tasks.title"));
        let subtitle = format!(
            " {}{sep}{} ",
            tr_args("tasks.position_run", json!({"run":s.run+1,"runs":runs})),
            tr_args(
                "tasks.position_agent",
                json!({"agent":s.agent+1,"agents":count})
            )
        );
        drop(s);
        Ok(tasks_panel(
            &title, &subtitle, visible, width, budget, "accent",
        ))
    }
    pub fn handle_key(&mut self, key: &str) -> bool {
        if matches!(key, "escape" | "c-c" | "q" | "Q") {
            self.finish();
            return true;
        }
        let mut s = self.state.lock();
        match key {
            "left" | "h" | "right" | "l" => {
                let n = self.session.lock().subagent_runs.len();
                if n > 0 {
                    s.release();
                    s.run = if matches!(key, "left" | "h") {
                        s.run.saturating_sub(1)
                    } else {
                        (s.run + 1).min(n - 1)
                    };
                    s.agent = 0;
                    s.offset = 0
                }
            }
            "up" | "k" | "c-p" | "down" | "j" | "c-n" => {
                let session = self.session.lock();
                if let Some(run) = session.subagent_runs.get(s.run) {
                    let count = run
                        .get("buffers")
                        .and_then(Value::as_array)
                        .map_or(0, Vec::len);
                    s.release();
                    s.agent = if matches!(key, "up" | "k" | "c-p") {
                        s.agent.saturating_sub(1)
                    } else {
                        (s.agent + 1).min(count.saturating_sub(1))
                    };
                    s.offset = 0;
                }
            }
            "pageup" => s.offset = s.offset.saturating_sub(s.page),
            "pagedown" => s.offset = s.offset.saturating_add(s.page),
            "home" => s.offset = 0,
            "end" => s.offset = s.total,
            _ => {}
        }
        true
    }
}
impl Drop for TasksOverlay {
    fn drop(&mut self) {
        self._release_selection()
    }
}
impl Overlay for TasksOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let budget = self
            .budget
            .unwrap_or_else(|| _term_rows().saturating_sub(3));
        let lines = self
            .render_page(width as usize, budget)
            .unwrap_or_else(|e| vec![Line::styled(e, style("error"))]);
        Renderable::Styled(Text::from(lines))
    }
    fn hint(&self) -> &str {
        &self.hint
    }
    fn handle_key(&mut self, key: &str, _event: Option<&Event>) -> bool {
        TasksOverlay::handle_key(self, key)
    }
    fn version(&self) -> Option<Value> {
        Some(json!(TasksOverlay::version(self)))
    }
    fn is_finished(&self) -> bool {
        self.closed
    }
    fn tick(&mut self, _now: Instant) -> bool {
        let revision = self.state.lock().load_revision;
        let changed = revision != self.observed_revision;
        self.observed_revision = revision;
        changed
    }
}

pub(super) fn tasks_panel(
    title: &str,
    subtitle: &str,
    content: Lines,
    width: usize,
    budget: usize,
    role: &str,
) -> Lines {
    let padding = super::super::configuration::legacy_read::ui_for_render()
        .get("paddings.subagent_panel", Value::Null);
    let offset = |index: usize| {
        padding
            .get(index)
            .and_then(Value::as_u64)
            .unwrap_or(0)
            .min(256) as usize
    };
    let pad = match padding.as_array().map(Vec::len) {
        Some(1) => [offset(0); 4],
        Some(2) => [offset(0), offset(1), offset(0), offset(1)],
        Some(4) => std::array::from_fn(offset),
        _ => [0, 1, 0, 1],
    };
    // Rich Panel reserves the same two border columns for SIMPLE as for
    // a visible box. Its title is centered and the footer is right aligned.
    let box_glyphs = match cfg("borders.subagent").as_str() {
        "SQUARE" | "SQUARE_DOUBLE_HEAD" => ['┌', '─', '┐', '│', '│', '└', '─', '┘'],
        "ROUNDED" => ['╭', '─', '╮', '│', '│', '╰', '─', '╯'],
        "DOUBLE" | "DOUBLE_EDGE" => ['╔', '═', '╗', '║', '║', '╚', '═', '╝'],
        "HEAVY" | "HEAVY_EDGE" => ['┏', '━', '┓', '┃', '┃', '┗', '━', '┛'],
        "HEAVY_HEAD" => ['┏', '━', '┓', '│', '│', '└', '─', '┘'],
        "ASCII" | "ASCII2" | "ASCII_DOUBLE_HEAD" => ['+', '-', '+', '|', '|', '+', '-', '+'],
        "HORIZONTALS" => [' ', '─', ' ', ' ', ' ', ' ', '─', ' '],
        "MARKDOWN" => [' ', ' ', ' ', '|', '|', ' ', ' ', ' '],
        _ => [' '; 8],
    };
    let [tl, h, tr, left, right, bl, bottom, br] = box_glyphs;
    let width = width.max(3);
    let inner = width - 2;
    let border = style(role);
    let rail = |label: &str, l: char, filler: char, r: char, center: bool| {
        let fill = filler.to_string();
        if label.is_empty() || width <= 4 {
            return Line::styled(format!("{l}{}{r}", fill.repeat(inner)), border);
        }
        let label = format!(" {} ", label.replace('\n', " "));
        let value = clip_visible(&label, width - 4, "");
        let free = width - 4 - visible_width(&value);
        let before = if center { free / 2 } else { free };
        Line::styled(
            format!(
                "{l}{filler}{}{value}{}{filler}{r}",
                fill.repeat(before),
                fill.repeat(free - before)
            ),
            border,
        )
    };
    let height = budget.max(3);
    let [top, pad_right, pad_bottom, pad_left] = pad;
    let pad_left = pad_left.min(inner);
    let pad_right = pad_right.min(inner - pad_left);
    let room = inner - pad_left - pad_right;
    let content = content
        .into_iter()
        .flat_map(|line| {
            if room > 0 && visible_width(&line.to_string()) > room {
                rich_wrapped_line(&line, room)
            } else {
                vec![line]
            }
        })
        .collect::<Vec<_>>();
    let mut rows = vec![rail(title, tl, h, tr, true)];
    for row in 0..height - 2 {
        let body = row
            .checked_sub(top)
            .and_then(|index| content.get(index))
            .filter(|_| row < (height - 2).saturating_sub(pad_bottom));
        if left == ' ' && right == ' ' && body.is_none_or(|line| line.width() == 0) {
            rows.push(Line::default());
            continue;
        }
        let mut line = Line::from(Span::styled(left.to_string(), border));
        line.push_span(Span::raw(" ".repeat(pad_left)));
        let mut room = room;
        if let Some(body) = body {
            for span in &body.spans {
                let text = clip_visible(&span.content, room, "");
                room -= visible_width(&text);
                line.push_span(Span::styled(text, body.style.patch(span.style)));
                if room == 0 {
                    break;
                }
            }
        }
        if right != ' ' {
            line.push_span(Span::raw(" ".repeat(room + pad_right)));
            line.push_span(Span::styled(right.to_string(), border));
        }
        rows.push(line);
    }
    rows.push(rail(subtitle, bl, bottom, br, false));
    rows
}
pub(super) fn panel_with_role(
    title: &str,
    subtitle: &str,
    lines: Lines,
    width: usize,
    budget: usize,
    role: &str,
) -> Lines {
    panel_with_padding(
        title,
        subtitle,
        lines,
        width,
        budget,
        role,
        Padding::new(2, 2, 1, 1),
    )
}
pub(super) fn panel_with_padding(
    title: &str,
    subtitle: &str,
    lines: Lines,
    width: usize,
    budget: usize,
    role: &str,
    padding: Padding,
) -> Lines {
    let width = width.clamp(3, u16::MAX as usize) as u16;
    let height = budget.clamp(3, u16::MAX as usize) as u16;
    let area = Rect::new(0, 0, width, height);
    let mut buffer = Buffer::empty(area);
    let border = match cfg("borders.subagent").to_ascii_lowercase().as_str() {
        "rounded" => BorderType::Rounded,
        "double" => BorderType::Double,
        "heavy" | "thick" => BorderType::Thick,
        _ => BorderType::Plain,
    };
    let block = Block::bordered()
        .border_type(border)
        .border_style(style(role))
        .title(clip_visible(title, width.saturating_sub(2) as usize, "…"))
        .title_bottom(Line::raw(subtitle.to_owned()).right_aligned())
        .padding(padding);
    Paragraph::new(lines).block(block).render(area, &mut buffer);
    let mut output = Vec::with_capacity(height as usize);
    for y in 0..height {
        let mut line = Line::default();
        let mut x = 0;
        while x < width {
            let cell = &buffer[(x, y)];
            let paint = cell.style();
            let symbol = cell.symbol();
            if let Some(span) = line.spans.last_mut().filter(|s| s.style == paint) {
                span.content.to_mut().push_str(symbol)
            } else {
                line.push_span(Span::styled(symbol.to_string(), paint))
            }
            x = x.saturating_add(visible_width(symbol).max(1) as u16);
        }
        output.push(line)
    }
    output
}
