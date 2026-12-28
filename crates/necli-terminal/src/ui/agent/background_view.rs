//! Per-presentation job rows and scrollable output. Only snapshots cross thread boundaries.
use super::{
    super::{
        configuration::{
            i18n::format_duration,
            legacy_read::{current_ui_settings, use_ui_settings},
        },
        overlay::{Overlay, OverlayProperties},
        rendering::Renderable,
        text_layout::{clip_visible, visible_width, wrap_visible},
    },
    projection::CliAgentProjection,
    renderer_primitives::Lines,
    subagent_overlays::panel_with_padding,
    tool_view::show_tool_combined,
    working_view::{cfg, strong, style, tr},
};
use crate::{
    core::{
        models::{
            background::{BackgroundJobSnapshot, BackgroundJobState},
            tools::{ToolCall, ToolResult},
        },
        ports::{background::BackgroundProcessControl, settings::SettingsPort},
    },
    infrastructure::tools::runtime::background::monotonic,
};
use crossterm::event::Event;
use indexmap::IndexMap;
use parking_lot::Mutex;
use ratatui::{
    text::{Line, Text},
    widgets::Padding,
};
use serde_json::{json, Value};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Weak,
    },
    time::Instant,
};

pub type Processes = Weak<dyn BackgroundProcessControl>;
pub type Views = IndexMap<String, BackgroundTaskView>;
type Job = Arc<Mutex<BackgroundJobSnapshot>>;

pub fn _short(text: &str, width: usize) -> String {
    clip_visible(
        &text.split_whitespace().collect::<Vec<_>>().join(" "),
        width,
        "…",
    )
}
pub fn _elapsed(job: &BackgroundJobSnapshot) -> f64 {
    let end = if job.finished_at != 0. {
        job.finished_at
    } else {
        monotonic()
    };
    (end - job.started_at).max(0.)
}
pub fn _status(job: &BackgroundJobSnapshot) -> (String, &'static str) {
    match job.status.as_str() {
        "done" => (cfg("symbols.done"), "success"),
        "error" | "timeout" => (cfg("symbols.error"), "error"),
        "cancelled" => (cfg("symbols.stopped"), "warning"),
        _ => (cfg("symbols.pending"), "warning"),
    }
}
fn set_state(job: &mut BackgroundJobSnapshot, state: &BackgroundJobState) {
    if job.id != state.id {
        return;
    }
    job.command.clone_from(&state.command);
    job.cwd.clone_from(&state.cwd);
    job.source_tool_call_id
        .clone_from(&state.source_tool_call_id);
    job.status.clone_from(&state.status);
    job.exit_code = state.exit_code;
    job.started_at = state.started_at;
    job.finished_at = state.finished_at;
    job.delivered = state.delivered;
    job.revision = state.revision;
    job.cancel_requested = state.cancel_requested;
    job.deliver_result = state.deliver_result;
    job.visible = state.visible;
    job.timeout = state.timeout;
}
#[derive(Clone)]
pub struct BackgroundTaskView {
    pub job: Job,
    processes: Option<Processes>,
    settings: Arc<dyn SettingsPort>,
    opened: Arc<AtomicBool>,
    invalidating: Arc<AtomicBool>,
}
impl BackgroundTaskView {
    pub fn new(job: BackgroundJobSnapshot, processes: Option<Processes>) -> Self {
        Self {
            job: Arc::new(Mutex::new(job)),
            processes,
            settings: current_ui_settings(),
            opened: Arc::default(),
            invalidating: Arc::default(),
        }
    }
    pub fn label(job: &BackgroundJobSnapshot, width: usize) -> String {
        let glyph = _status(job).0;
        let tail = format!(
            "{}{}{}",
            job.id,
            cfg("symbols.separator"),
            format_duration(_elapsed(job), false, false)
        );
        let budget = width.saturating_sub(visible_width(&tail) + 8).max(12);
        format!(
            "{glyph} {} {}  {tail}",
            cfg("activity_icons.working"),
            _short(&job.command, budget)
        )
    }
    pub fn cancel(&self) -> bool {
        let id = self.job.lock().id.clone();
        self.processes
            .as_ref()
            .and_then(Weak::upgrade)
            .is_some_and(|p| p.cancel_background(&id))
    }
    pub fn open(&self) -> Option<BackgroundTaskOverlay> {
        if self.opened.swap(true, Ordering::AcqRel) {
            return None;
        }
        let mut overlay = BackgroundTaskOverlay::new(self.job.clone(), self.processes.clone());
        overlay.opened = Some(self.opened.clone());
        Some(overlay)
    }
    fn attach(&self, projection: &mut CliAgentProjection) {
        let job = self.job.clone();
        let key = format!("background-{}", job.lock().id);
        let settings = self.settings.clone();
        projection.dynamic.insert(
            key,
            Arc::new(move || {
                use_ui_settings(settings.clone(), || {
                    let width = crossterm::terminal::size().map_or(80, |s| s.0 as usize);
                    vec![Line::raw(Self::label(&job.lock(), width))]
                })
            }),
        );
    }
    fn detach(&self, projection: &mut CliAgentProjection) -> Result<(), String> {
        let job = self.job.lock().clone();
        projection
            .dynamic
            .shift_remove(&format!("background-{}", job.id));
        if job.status == "running" || (!job.deliver_result && job.status != "cancelled") {
            return Ok(());
        }
        if super::minimal::enabled(self.settings.as_ref()) {
            if job.status != "done" {
                super::plan_view::print_block(
                    projection,
                    vec![ratatui::text::Line::raw(format!(
                        "Background command: {}",
                        job.status
                    ))],
                );
            }
            return Ok(());
        }
        let result = ToolResult {
            name: "shell".into(),
            status: if job.status == "done" { "ok" } else { "error" }.into(),
            output: job.output.clone(),
            exit_code: job.exit_code,
            command: job.command.clone(),
            elapsed: _elapsed(&job),
            ..Default::default()
        };
        let call = ToolCall {
            args: json!({"command":job.command,"background":true})
                .as_object()
                .unwrap()
                .clone(),
            command: job.command,
            ..Default::default()
        };
        use_ui_settings(self.settings.clone(), || {
            show_tool_combined(projection, &call, &result, "", "")
        })
    }
    pub fn invalidate(&self, projection: &CliAgentProjection) {
        let Some(refresh) = projection.refresh_activity.clone() else {
            return;
        };
        let Ok(runtime) = tokio::runtime::Handle::try_current() else {
            refresh();
            return;
        };
        if self.invalidating.swap(true, Ordering::AcqRel) {
            return;
        }
        let flag = Arc::downgrade(&self.invalidating);
        runtime.spawn(async move {
            tokio::task::yield_now().await;
            if let Some(flag) = flag.upgrade() {
                flag.store(false, Ordering::Release);
                refresh()
            }
        });
    }
}

#[derive(Default)]
struct Page {
    viewport: Option<usize>,
    offset: usize,
    page: usize,
    follow: bool,
    total: usize,
    key: Option<(usize, i64, usize, Value)>,
    lines: Lines,
}
pub struct BackgroundTaskOverlay {
    pub job: Job,
    pub budget: usize,
    processes: Option<Processes>,
    page: Mutex<Page>,
    opened: Option<Arc<AtomicBool>>,
    owner_active: Option<Arc<AtomicBool>>,
    closed: bool,
    last_tick: u64,
    hint: String,
    running_hint: String,
}
impl BackgroundTaskOverlay {
    pub fn new(job: Job, processes: Option<Processes>) -> Self {
        let hint = tr("background.task_hint");
        let running_hint = format!(
            "{hint}{}{}",
            cfg("symbols.separator"),
            tr("background.cancel_hint")
        );
        Self {
            job,
            budget: 20,
            processes,
            page: Mutex::new(Page {
                follow: true,
                page: 1,
                ..Default::default()
            }),
            opened: None,
            owner_active: None,
            closed: false,
            last_tick: 0,
            hint,
            running_hint,
        }
    }
    pub fn close_when_owner_finishes(mut self, owner_active: Arc<AtomicBool>) -> Self {
        self.owner_active = Some(owner_active);
        self
    }
    pub fn version(&self) -> (i64, usize, bool, u64) {
        if let Some(processes) = self.processes.as_ref().and_then(Weak::upgrade) {
            let id = self.job.lock().id.clone();
            if let Some(current) = processes.snapshot_job_state(&id) {
                set_state(&mut self.job.lock(), &current)
            }
        }
        let job = self.job.lock();
        let page = self.page.lock();
        let tick = if job.status == "running" {
            (monotonic() * 5.) as u64
        } else {
            0
        };
        (job.revision, page.offset, page.follow, tick)
    }
    fn make_lines(&self, job: &BackgroundJobSnapshot, width: usize) -> Lines {
        let indent = " ".repeat(width.saturating_sub(2).min(2));
        let content_width = width - indent.len();
        let append = |rows: &mut Lines, raw: &str, paint| {
            for line in wrap_visible(raw, content_width) {
                let text = clip_visible(&line, content_width, "…");
                rows.push(Line::styled(format!("{indent}{text}"), paint));
            }
        };
        let mut lines = vec![Line::styled("Command", strong("accent"))];
        if job.command.is_empty() {
            append(&mut lines, "", style("fg_primary"))
        }
        for raw in job.command.lines() {
            append(&mut lines, raw, style("fg_primary"))
        }
        lines.extend([Line::default(), Line::styled("Output", strong("warning"))]);
        let output = if let Some(processes) = self.processes.as_ref().and_then(Weak::upgrade) {
            processes.snapshot_job_output(&job.id, Some(50_000))
        } else {
            let start = job
                .output
                .char_indices()
                .rev()
                .nth(49_999)
                .map_or(0, |(i, _)| i);
            job.output[start..].to_owned()
        };
        if output.is_empty() {
            append(&mut lines, &tr("background.no_output"), style("secondary"));
        } else {
            for raw in output.trim_end().lines() {
                if raw.is_empty() {
                    lines.push(Line::default())
                } else {
                    append(&mut lines, raw, style("dim_text"))
                }
            }
        }
        lines
    }
    pub fn render_page(&self, width: usize) -> Lines {
        let width = width.min(usize::from(u16::MAX));
        let settings = current_ui_settings();
        let job = self.job.lock();
        let mut page = self.page.lock();
        let budget = page
            .viewport
            .unwrap_or(self.budget)
            .min(usize::from(u16::MAX));
        if width == 0 || budget == 0 {
            return Vec::new();
        }
        let (glyph, role) = _status(&job);
        let sep = cfg("symbols.separator");
        let title = format!(" {glyph} Background{sep}{} ", job.id);
        let subtitle = format!(
            " {}{sep}{} ",
            job.status,
            format_duration(_elapsed(&job), false, false)
        );
        if width < 3 || budget < 3 {
            let marker = |text| Line::styled(clip_visible(text, width, "…"), style(role));
            let mut rows = vec![marker(&title)];
            if budget > 1 {
                rows.push(marker(&subtitle));
            }
            rows.resize(budget, Line::default());
            return rows;
        }
        // Keep the frame rails, but let the output use every interior row.
        let margin = width.saturating_sub(4).min(4) / 2;
        let key = (
            width,
            job.revision,
            Arc::as_ptr(&settings) as *const () as usize,
            settings.get("appearance_revision", Value::Null),
        );
        if page.key.as_ref() != Some(&key) {
            page.lines = self.make_lines(&job, width - 2 - 2 * margin);
            page.key = Some(key)
        }
        page.total = page.lines.len();
        page.page = budget - 2;
        let max = page.total.saturating_sub(page.page);
        page.offset = if page.follow {
            max
        } else {
            page.offset.min(max)
        };
        let mut visible = page
            .lines
            .iter()
            .skip(page.offset)
            .take(page.page)
            .cloned()
            .collect::<Lines>();
        visible.resize(page.page, Line::default());
        drop(job);
        drop(page);
        panel_with_padding(
            &title,
            &clip_visible(&subtitle, width - 2, "…"),
            visible,
            width,
            budget,
            role,
            Padding::horizontal(margin as u16),
        )
    }
    pub fn handle_key(&mut self, key: &str) -> bool {
        if matches!(key, "escape" | "c-c" | "q" | "Q") {
            self.closed = true;
            self.release();
            return true;
        }
        if key == "c-x" {
            let job = self.job.lock();
            let id = (job.status == "running").then(|| job.id.clone());
            drop(job);
            if let Some((p, id)) = self.processes.as_ref().and_then(Weak::upgrade).zip(id) {
                p.cancel_background(&id);
            }
            return true;
        }
        let mut page = self.page.lock();
        match key {
            "up" | "k" | "c-p" => {
                page.follow = false;
                page.offset = page.offset.saturating_sub(1)
            }
            "down" | "j" | "c-n" => {
                page.offset = page.offset.saturating_add(1);
                if page.offset >= page.total.saturating_sub(page.page) {
                    page.follow = true
                }
            }
            "pageup" => {
                page.follow = false;
                page.offset = page.offset.saturating_sub(page.page)
            }
            "pagedown" => page.offset = page.offset.saturating_add(page.page),
            "home" => {
                page.follow = false;
                page.offset = 0
            }
            "end" => page.follow = true,
            _ => {}
        }
        true
    }
    fn release(&mut self) {
        if let Some(flag) = self.opened.take() {
            flag.store(false, Ordering::Release)
        }
    }
}
impl Drop for BackgroundTaskOverlay {
    fn drop(&mut self) {
        self.release()
    }
}
impl Overlay for BackgroundTaskOverlay {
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
    fn set_viewport(&self, rows: usize, _: usize) {
        self.page.lock().viewport = Some(rows);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        Renderable::Styled(Text::from(self.render_page(width as usize)))
    }
    fn hint(&self) -> &str {
        if self.job.lock().status == "running" {
            &self.running_hint
        } else {
            &self.hint
        }
    }
    fn handle_key(&mut self, key: &str, _event: Option<&Event>) -> bool {
        Self::handle_key(self, key)
    }
    fn is_finished(&self) -> bool {
        self.closed
            || self
                .owner_active
                .as_ref()
                .is_some_and(|flag| !flag.load(Ordering::Acquire))
    }
    fn version(&self) -> Option<Value> {
        Some(json!(Self::version(self)))
    }
    fn tick(&mut self, _now: Instant) -> bool {
        if self.is_finished() {
            return true;
        }
        let tick = self.version().3;
        let changed = tick != self.last_tick;
        self.last_tick = tick;
        changed
    }
}

pub fn attach_background_job(
    views: &mut Views,
    projection: &mut CliAgentProjection,
    job: &BackgroundJobSnapshot,
    processes: Option<Processes>,
) -> Result<(), String> {
    let view = BackgroundTaskView::new(job.clone(), processes);
    if job.status != "running" {
        views.shift_remove(&job.id);
        return view.detach(projection);
    }
    if job.delivered && job.deliver_result {
        views.shift_remove(&job.id);
        return Ok(());
    }
    view.attach(projection);
    views.insert(job.id.clone(), view);
    Ok(())
}
pub fn update_background_job(
    views: &mut Views,
    projection: &mut CliAgentProjection,
    job: &BackgroundJobSnapshot,
) -> Result<(), String> {
    if let Some(view) = views.get(&job.id) {
        view.job.lock().clone_from(job);
        if job.status != "running" {
            return detach_background_job(views, projection, &job.id);
        }
        view.invalidate(projection)
    }
    Ok(())
}
pub fn update_background_progress(
    views: &mut Views,
    projection: &mut CliAgentProjection,
    job: &BackgroundJobState,
) -> Result<(), String> {
    if let Some(view) = views.get(&job.id) {
        set_state(&mut view.job.lock(), job);
        if job.status != "running" {
            return detach_background_job(views, projection, &job.id);
        }
        view.invalidate(projection)
    }
    Ok(())
}
pub fn detach_background_job(
    views: &mut Views,
    projection: &mut CliAgentProjection,
    id: &str,
) -> Result<(), String> {
    if let Some(view) = views.shift_remove(id) {
        view.detach(projection)?
    }
    Ok(())
}
