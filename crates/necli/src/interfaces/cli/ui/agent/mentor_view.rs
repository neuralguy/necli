//! Reviewer activity, history, and mentor-row actions use the same bounded
//! execution buffers and line cache as the normal subagent overlay.
use super::{
    super::{
        overlay::{Overlay, OverlayProperties},
        rendering::Renderable,
        text_layout::clip_visible,
    },
    renderer_primitives::Lines,
    subagent_overlays::panel_with_role,
    subagent_read_model::{ChangeCallback, SubagentBuffer, SubagentControlProtocol},
    subagent_renderer::ExecutionLineCache,
    subagent_view::{_full_argument_lines, _wrap_preserve, SharedBuffer},
    working_view::{cfg, strong, style, tr, tr_args},
};
use crate::infrastructure::tools::runtime::background::monotonic;
use crossterm::event::Event;
use parking_lot::Mutex;
use ratatui::text::{Line, Text};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Weak,
    },
    time::Instant,
};

pub type ControlFactory = Arc<dyn Fn() -> Arc<dyn SubagentControlProtocol> + Send + Sync>;
/// Frontends enqueue the overlay on their UI thread and own it until dismissal.
pub trait MentorShell: Send + Sync {
    fn invalidate(&self);
    fn set_mentor(&self, text: &str, open: ChangeCallback, status: &str);
    fn run_overlay(&self, overlay: MentorOverlay);
}
pub struct MentorState {
    pub text: String,
    pub model_label: String,
    pub buffers: Vec<SharedBuffer>,
    pub status: &'static str,
}
struct MentorInner {
    state: Mutex<MentorState>,
    shell: Option<Arc<dyn MentorShell>>,
    control_factory: ControlFactory,
    overlay_open: AtomicBool,
}
#[derive(Clone)]
pub struct MentorView(Arc<MentorInner>);
impl MentorView {
    pub fn new(
        text: impl Into<String>,
        model_label: impl Into<String>,
        shell: Option<Arc<dyn MentorShell>>,
        control_factory: ControlFactory,
    ) -> Self {
        Self(Arc::new(MentorInner {
            state: Mutex::new(MentorState {
                text: text.into(),
                model_label: model_label.into(),
                buffers: vec![],
                status: "idle",
            }),
            control_factory,
            shell,
            overlay_open: AtomicBool::new(false),
        }))
    }
    pub fn state(&self) -> parking_lot::MutexGuard<'_, MentorState> {
        self.0.state.lock()
    }
    pub fn begin_review(&self) -> SharedBuffer {
        let (index, text, label) = {
            let state = self.state();
            (
                state.buffers.len(),
                state.text.clone(),
                state.model_label.clone(),
            )
        };
        let mut buffer = SubagentBuffer::new(index as i64, text);
        buffer.model_label = label;
        buffer.phase = "Mentor".into();
        buffer.label = tr_args("mentor.review_n", json!({"n":index+1}));
        buffer.role = "mentor".into();
        buffer.control = Some((self.0.control_factory)());
        let shell = self.0.shell.as_ref().map(Arc::downgrade);
        buffer.bind_change(Some(Arc::new(move || {
            if let Some(active) = shell.as_ref().and_then(Weak::upgrade) {
                active.invalidate()
            }
        })));
        buffer.on_start();
        let buffer = Arc::new(Mutex::new(buffer));
        {
            let mut state = self.state();
            state.buffers.push(buffer.clone());
            state.status = "checking";
        }
        self.sync_shell();
        buffer
    }
    pub fn set_verdict(&self, verdict: &str) {
        self.state().status = if verdict == "PASS" { "pass" } else { "fail" };
        self.sync_shell();
    }
    pub fn set_error(&self, error: &str) {
        let last = self.state().buffers.last().cloned();
        if let Some(buffer) = last {
            let mut buffer = buffer.lock();
            if !matches!(buffer.status.as_str(), "done" | "error") {
                buffer.on_error(error)
            }
        }
        self.state().status = "fail";
        self.sync_shell();
    }
    pub fn set_task(&self, text: impl Into<String>) {
        self.state().text = text.into();
        self.sync_shell();
    }
    pub fn open(&self) {
        let Some(shell) = self.0.shell.as_ref() else {
            return;
        };
        if self.0.overlay_open.swap(true, Ordering::AcqRel) {
            return;
        }
        let mut overlay = MentorOverlay::new(self.clone());
        overlay.registered = true;
        shell.run_overlay(overlay);
    }
    fn sync_shell(&self) {
        if let Some(shell) = &self.0.shell {
            let weak = Arc::downgrade(&self.0);
            let (text, status) = {
                let state = self.state();
                (state.text.clone(), state.status)
            };
            shell.set_mentor(
                &text,
                Arc::new(move || {
                    if let Some(active) = weak.upgrade() {
                        Self(active).open()
                    }
                }),
                status,
            );
        }
    }
}
struct Navigation {
    offset: usize,
    page: usize,
    follow: bool,
    total: usize,
    budget: usize,
    caches: HashMap<usize, ExecutionLineCache>,
}
pub struct MentorOverlay {
    pub view: MentorView,
    nav: Mutex<Navigation>,
    hint: String,
    closed: bool,
    registered: bool,
    last_version: Option<Value>,
}
impl Drop for MentorOverlay {
    fn drop(&mut self) {
        self.release()
    }
}
impl MentorOverlay {
    pub fn new(view: MentorView) -> Self {
        Self {
            view,
            nav: Mutex::new(Navigation {
                offset: 0,
                page: 1,
                follow: true,
                total: 0,
                budget: 10,
                caches: HashMap::new(),
            }),
            hint: [
                "mentor.hint_scroll",
                "mentor.hint_page",
                "mentor.hint_close",
            ]
            .map(tr)
            .join(&cfg("symbols.separator")),
            closed: false,
            registered: false,
            last_version: None,
        }
    }
    fn release(&mut self) {
        if self.registered {
            self.view.0.overlay_open.store(false, Ordering::Release);
            self.registered = false;
        }
    }
    pub fn version(&self) -> Value {
        let (buffers, checking) = {
            let s = self.view.state();
            (s.buffers.clone(), s.status == "checking")
        };
        let mut active = false;
        let revisions = buffers
            .iter()
            .map(|buffer| {
                let b = buffer.lock();
                active |= !matches!(b.status.as_str(), "done" | "error");
                b.revision
            })
            .collect::<Vec<_>>();
        let nav = self.nav.lock();
        json!([
            revisions,
            nav.offset,
            nav.follow,
            if checking && active {
                (monotonic() * 2.0) as u64
            } else {
                0
            }
        ])
    }
    #[doc(hidden)]
    pub fn read_cached_execution<T>(
        &self,
        buffer: &SharedBuffer,
        read: impl FnOnce(&ExecutionLineCache) -> T,
    ) -> Option<T> {
        self.nav
            .lock()
            .caches
            .get(&(Arc::as_ptr(buffer) as usize))
            .map(read)
    }
    pub fn render_page(&self, width: usize, budget: usize) -> Result<Lines, String> {
        let (buffers, text, label, status) = {
            let s = self.view.state();
            (
                s.buffers.clone(),
                s.text.clone(),
                s.model_label.clone(),
                s.status,
            )
        };
        let mut nav = self.nav.lock();
        let inner = width.saturating_sub(6).max(20);
        nav.caches.retain(|key, _| {
            buffers
                .iter()
                .any(|buffer| Arc::as_ptr(buffer) as usize == *key)
        });
        let mut lines = vec![];
        for (i, buffer) in buffers.iter().enumerate() {
            if i > 0 {
                lines.push(Line::default())
            }
            lines.push(Line::styled(
                tr_args("mentor.review_n", json!({"n":i+1})),
                strong("mentor"),
            ));
            let cache = nav.caches.entry(Arc::as_ptr(buffer) as usize).or_default();
            lines.extend_from_slice(cache.render_with(
                &buffer.lock(),
                inner,
                false,
                _wrap_preserve,
                _full_argument_lines,
            )?);
        }
        if lines.is_empty() {
            lines.push(Line::styled(
                format!("  {}", tr("mentor.no_reviews")),
                style("secondary"),
            ))
        }
        nav.total = lines.len();
        nav.page = budget.saturating_sub(4).max(1);
        let maximum = nav.total.saturating_sub(nav.page);
        nav.offset = if nav.follow {
            maximum
        } else {
            nav.offset.min(maximum)
        };
        let mut visible = lines
            .into_iter()
            .skip(nav.offset)
            .take(nav.page)
            .collect::<Lines>();
        visible.resize(nav.page, Line::default());
        let title = clip_visible(
            &format!(
                " {} {text}{}{label}",
                cfg("symbols.mentor"),
                cfg("symbols.separator")
            ),
            width.saturating_sub(2).max(8),
            "…",
        );
        let role = match status {
            "checking" => "warning",
            "fail" => "error",
            _ => "mentor",
        };
        Ok(panel_with_role(
            &format!("{title} "),
            "",
            visible,
            width,
            budget.max(3),
            role,
        ))
    }
    pub fn handle_key(&mut self, key: &str) -> bool {
        if matches!(key, "escape" | "c-c" | "q" | "Q") {
            self.closed = true;
            self.release();
            return true;
        }
        let mut n = self.nav.lock();
        match key {
            "up" | "k" | "c-p" => {
                n.follow = false;
                n.offset = n.offset.saturating_sub(1);
            }
            "down" | "j" | "c-n" => {
                n.offset += 1;
                if n.offset >= n.total.saturating_sub(n.page) {
                    n.follow = true
                }
            }
            "pageup" => {
                n.follow = false;
                n.offset = n.offset.saturating_sub(n.page);
            }
            "pagedown" => n.offset += n.page,
            "home" => {
                n.follow = false;
                n.offset = 0;
            }
            "end" => n.follow = true,
            _ => {}
        }
        true
    }
}
impl Overlay for MentorOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            expand_height: true,
            restore_input_to_bottom: true,
            ..Default::default()
        }
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let budget = self.nav.lock().budget;
        Renderable::Styled(Text::from(
            self.render_page(width as usize, budget)
                .unwrap_or_else(|e| vec![Line::styled(e, style("error"))]),
        ))
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.nav.lock().budget = rows.saturating_sub(3).max(3)
    }
    fn hint(&self) -> &str {
        &self.hint
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        MentorOverlay::handle_key(self, key)
    }
    fn version(&self) -> Option<Value> {
        Some(MentorOverlay::version(self))
    }
    fn is_finished(&self) -> bool {
        self.closed
    }
    fn tick(&mut self, _: Instant) -> bool {
        let version = MentorOverlay::version(self);
        if self.last_version.as_ref() == Some(&version) {
            return false;
        }
        self.last_version = Some(version);
        true
    }
}
