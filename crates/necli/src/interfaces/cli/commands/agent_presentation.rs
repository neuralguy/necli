use crate::{
    application::{
        agent::context::{AgentContext, SharedContext},
        planning::service::PlanService,
        sessions::service::SharedSession,
    },
    core::{
        models::{
            agent_events::PlanUpdated,
            events::{AgentEvent, BackgroundJobEvent},
        },
        ports::{
            background::BackgroundProcessControl, diagnostics::DiagnosticSink, events::EventSink,
            settings::SettingsPort,
        },
    },
    interfaces::cli::ui::{
        agent::{
            background_view::BackgroundTaskView,
            plan_view::_PLAN_ZONE,
            projection::{CliAgentProjection, ProjectionEventSink},
            subagent_view::{LiveActivityOverlay, SubagentTracker},
        },
        configuration::legacy_read::use_ui_settings,
        mascot_hooks::{MascotHooks, SharedMascotHooks},
        mascot_talk::Talker,
        rows::ActivityRowSpec,
        shell::ShellUpdate,
        terminal::term_size,
    },
};
use parking_lot::Mutex;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Weak,
};
use tokio::sync::mpsc;

/// Per-run presenter. This fallback binds the caller's UI settings even
/// before a shell exists or when an event arrives on a background thread.
pub struct RunPresenter {
    pub projector: ProjectionEventSink,
    settings: Arc<dyn SettingsPort>,
    context: Option<Weak<Mutex<AgentContext>>>,
}
impl EventSink for RunPresenter {
    fn emit(&self, event: &AgentEvent) {
        use_ui_settings(self.settings.clone(), || {
            self.projector
                .emit_with_context(event, self.context.as_ref().and_then(Weak::upgrade))
        });
    }
}
pub fn create_run_presenter(
    mut projection: CliAgentProjection,
    settings: Arc<dyn SettingsPort>,
    live: bool,
    processes: Option<&Arc<dyn BackgroundProcessControl>>,
    mascot_hooks: Option<SharedMascotHooks>,
) -> RunPresenter {
    let context = projection
        .context
        .take()
        .map(|owner| Arc::downgrade(&owner));
    let projector = ProjectionEventSink::new(projection);
    {
        let mut presenter = projector.presenter.lock();
        presenter.live = live;
        presenter.mascot_hooks = mascot_hooks;
        if let Some(processes) = processes {
            presenter.bind_processes(processes)
        }
    }
    RunPresenter {
        projector,
        settings,
        context,
    }
}
/// Reload active progress only. Completed plans must not become duplicate
/// history items when a user switches sessions or starts another turn.
pub fn restore_session_plan(
    service: Option<&Arc<Mutex<PlanService>>>,
    presenter: &dyn EventSink,
) -> Result<(), String> {
    let Some(service) = service else {
        return Ok(());
    };
    let plan = service.lock().load()?;
    if let Some(plan) = plan.filter(|p| !p.is_complete()) {
        presenter.emit(
            &PlanUpdated {
                plan,
                ..Default::default()
            }
            .into(),
        );
    }
    Ok(())
}
/// Keep the phrase pool and tool streaks private to this terminal session.
pub fn terminal_mascot_hooks(
    settings: Arc<dyn SettingsPort>,
    updates: mpsc::UnboundedSender<ShellUpdate>,
) -> Option<SharedMascotHooks> {
    use chrono::Timelike;
    if !settings
        .get("mascot.enabled", false.into())
        .as_bool()
        .unwrap_or(false)
    {
        return None;
    }
    let first_done = settings
        .get("mascot.first_run_shown", false.into())
        .as_bool()
        .unwrap_or(false);
    let talker = Mutex::new(Talker::new(first_done));
    let pick: crate::interfaces::cli::ui::mascot_hooks::Pick =
        Arc::new(move |event, force, count| talker.lock().pick(event, force, count));
    let updates = updates.downgrade();
    let pick_for_hint = pick.clone();
    let say: crate::interfaces::cli::ui::mascot_hooks::Say =
        Arc::new(move |event, force, count| {
            if let (Some(channel), Some(phrase)) =
                (updates.upgrade(), pick_for_hint(event, force, count))
            {
                let _ = channel.send(ShellUpdate::MascotHint(phrase));
            }
        });
    let greeting = if !first_done {
        let _ = settings.set_value("mascot.first_run_shown", true.into());
        "first_run"
    } else {
        match chrono::Local::now().hour() {
            6..=11 => "start_morning",
            12..=17 => "start_day",
            18..=22 => "start_evening",
            _ => "start_night",
        }
    };
    say(greeting, true, None);
    Some(Arc::new(Mutex::new(
        MascotHooks::new(say).with_picker(pick),
    )))
}
pub type SlowResponseHook = Arc<dyn Fn(std::time::Instant) -> Result<(), String> + Send + Sync>;
// Stream output and replay are published from different tasks. A completed
// paragraph no longer belongs to the live tail; it must not be queued just
// before an older snapshot replaces the transcript. Buffer only while that
// snapshot is being formatted, without holding the projection lock or
// blocking the stream. Release in FIFO order on success, error or cancellation.
#[derive(Default)]
struct ReplayQueue(Mutex<Option<Vec<ShellUpdate>>>);

pub(super) struct ReplayGuard<'a> {
    queue: &'a ReplayQueue,
    updates: &'a mpsc::UnboundedSender<ShellUpdate>,
}

impl ReplayQueue {
    fn begin<'a>(
        &'a self,
        updates: &'a mpsc::UnboundedSender<ShellUpdate>,
    ) -> Result<ReplayGuard<'a>, String> {
        let mut pending = self.0.lock();
        if pending.is_some() {
            return Err("A terminal history replay is already in progress".into());
        }
        *pending = Some(Vec::new());
        Ok(ReplayGuard {
            queue: self,
            updates,
        })
    }

    fn publish(&self, updates: &mpsc::UnboundedSender<ShellUpdate>, update: ShellUpdate) {
        let mut pending = self.0.lock();
        if let Some(batch) = pending.as_mut() {
            batch.push(update);
        } else {
            let _ = updates.send(update);
        }
    }
}

impl Drop for ReplayGuard<'_> {
    fn drop(&mut self) {
        // Keep publication ordered even if another frame arrives during drain.
        let mut pending = self.queue.0.lock();
        if let Some(batch) = pending.take() {
            for update in batch {
                let _ = self.updates.send(update);
            }
        }
    }
}

pub struct TerminalPresentation {
    expanded_preview: Mutex<Option<Arc<AtomicBool>>>,
    plan_expansion: Mutex<Option<Arc<AtomicBool>>>,
    route_observer: Mutex<Option<super::activity_display::RouteObserver>>,
    pub run: RunPresenter,
    updates: mpsc::UnboundedSender<ShellUpdate>,
    emitted_text: Arc<AtomicBool>,
    activity_keys: Mutex<Option<Vec<String>>>,
    replay_queue: ReplayQueue,
    pending_transcript: Arc<Mutex<Vec<crate::interfaces::cli::ui::shell::PresentationBlock>>>,
    check_slow_response: Mutex<Option<SlowResponseHook>>,
    _file_links: crate::infrastructure::tools::files::terminal_file::FileCapture,
}
impl TerminalPresentation {
    pub fn new(
        session: SharedSession,
        context: SharedContext,
        settings: Arc<dyn SettingsPort>,
        updates: mpsc::UnboundedSender<ShellUpdate>,
        diagnostics: Arc<dyn DiagnosticSink>,
    ) -> Self {
        let service = context.lock().plan_service.clone();
        let mut projection = CliAgentProjection::new(None, Some(diagnostics.clone()));
        projection.session = Some(session);
        projection.context = Some(context);
        projection.latex_converter = Some(Arc::new(|input| {
            Ok(crate::infrastructure::latex::convert_latex_fragment(input))
        }));
        use crate::interfaces::cli::ui::shell::PresentationBlock;
        let pending_transcript = Arc::new(Mutex::new(Vec::new()));
        let staged = pending_transcript.clone();
        projection.static_capture = Some(Arc::new(move |lines| {
            if !lines.is_empty() {
                staged.lock().push(PresentationBlock {
                    lines,
                    separator: false,
                    link: None,
                });
            }
        }));
        let staged = pending_transcript.clone();
        projection.block_capture = Some(Arc::new(move |lines| {
            if !lines.is_empty() {
                staged.lock().push(PresentationBlock {
                    lines,
                    separator: true,
                    link: None,
                });
            }
        }));
        let staged = pending_transcript.clone();
        projection.tool_block_capture = Some(Arc::new(move |lines, link| {
            if !lines.is_empty() {
                staged.lock().push(PresentationBlock {
                    lines,
                    separator: true,
                    link: Some(link),
                });
            }
        }));
        let presentation = Self {
            expanded_preview: Default::default(),
            plan_expansion: Default::default(),
            route_observer: Default::default(),
            run: create_run_presenter(projection, settings, true, None, None),
            updates,
            emitted_text: Arc::new(AtomicBool::new(false)),
            activity_keys: Mutex::new(None),
            replay_queue: ReplayQueue::default(),
            pending_transcript,
            check_slow_response: Mutex::new(None),
            _file_links:
                crate::infrastructure::tools::files::terminal_file::FileCapture::for_terminal(),
        };
        if let Err(error) = restore_session_plan(service.as_ref(), &presentation) {
            diagnostics.record(
                "warning",
                "terminal.plan_restore_failed",
                "Could not restore the session plan",
                serde_json::json!({"error":error}).as_object().unwrap(),
            );
        }
        presentation
    }
    pub fn bind_processes(&self, processes: &Arc<dyn BackgroundProcessControl>) {
        self.run
            .projector
            .presenter
            .lock()
            .bind_processes(processes);
        for job in processes.snapshots(None, true, false) {
            self.run.emit(
                &BackgroundJobEvent {
                    kind: "started".into(),
                    job,
                }
                .into(),
            );
        }
    }
    pub fn bind_mascot(&self, hooks: Option<SharedMascotHooks>) {
        self.set_slow_response_hook(hooks.clone().map(|hooks| {
            Arc::new(move |now| {
                hooks.lock().check_slow_response(now);
                Ok(())
            }) as SlowResponseHook
        }));
        self.run.projector.presenter.lock().mascot_hooks = hooks;
    }
    pub fn set_slow_response_hook(&self, hook: Option<SlowResponseHook>) {
        *self.check_slow_response.lock() = hook;
    }
    pub fn tick(&self, now: std::time::Instant) {
        let hook = self.check_slow_response.lock().clone();
        if let Some(hook) = hook {
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| hook(now)))
                .unwrap_or_else(|_| Err("optional mascot callback crashed".into()));
            if let Err(error) = result {
                self.check_slow_response.lock().take();
                let diagnostics = self.run.projector.projection.lock().diagnostics.clone();
                if let Some(sink) = diagnostics {
                    sink.record(
                        "warning",
                        "ui.mascot_slow_hook_failed",
                        "Disabled the optional mascot callback",
                        serde_json::json!({"error":error}).as_object().unwrap(),
                    );
                }
            }
        }
        self.refresh_preview();
    }
    /// A background pause can return control to the terminal between model
    /// requests. Only an automatic continuation of the same live turn may
    /// carry its working round to the newly installed presentation.
    pub(crate) fn inherit_waiting_round(&self, previous: &Self) {
        if !matches!(
            (&self.run.context, &previous.run.context),
            (Some(current), Some(prior)) if current.ptr_eq(prior)
        ) {
            return;
        }
        let session = self.run.projector.projection.lock().session.clone();
        let continuation = {
            let mut previous = previous.run.projector.projection.lock();
            match (
                session.as_ref(),
                previous.session.as_ref(),
                &previous.working,
            ) {
                (Some(current), Some(prior), Some(round))
                    if Arc::ptr_eq(current, prior) && round.active && round.waiting =>
                {
                    previous.working.take()
                }
                _ => None,
            }
        };
        self.run.projector.projection.lock().continuation = continuation;
    }
    pub(crate) fn refresh_waiting_time(&self) {
        let waiting = self
            .run
            .projector
            .projection
            .lock()
            .working
            .as_ref()
            .is_some_and(|round| round.active && round.waiting);
        if waiting {
            self.refresh_preview();
        }
    }
    pub(crate) async fn repaint_while<F: std::future::Future>(&self, work: F) -> F::Output {
        tokio::pin!(work);
        let mut timer = tokio::time::interval(std::time::Duration::from_millis(100));
        timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        // Progress must still advance while the provider has not sent a token.
        loop {
            tokio::select! {
                biased;
                completed = &mut work => return completed,
                _ = timer.tick() => self.tick(std::time::Instant::now()),
            }
        }
    }
    pub fn bind_expanded_preview(&self, flag: Arc<AtomicBool>) {
        *self.expanded_preview.lock() = Some(flag);
        self.sync_preview();
    }
    pub fn bind_plan_expansion(&self, flag: Arc<AtomicBool>) {
        *self.plan_expansion.lock() = Some(flag);
        self.refresh_preview();
    }
    pub fn reset_plan(&self) {
        use_ui_settings(self.run.settings.clone(), || {
            super::super::ui::agent::plan_view::reset_plan_panel(
                &mut self.run.projector.projection.lock(),
            );
        });
        self.refresh_preview();
    }
    fn sync_preview(&self) {
        let flag = self.expanded_preview.lock().clone();
        if let Some(flag) = flag {
            let expanded = flag.load(Ordering::Acquire);
            let mut projection = self.run.projector.projection.lock();
            projection.expanded_preview = expanded;
            projection.stream.expanded_preview = expanded;
        }
    }
    pub(super) fn begin_stream_replay(
        &self,
    ) -> Result<
        (
            crate::interfaces::cli::ui::agent::render_store::RenderStore,
            ReplayGuard<'_>,
        ),
        String,
    > {
        use crate::interfaces::cli::ui::agent::render_store::RenderStore;
        let projection = self.run.projector.projection.lock();
        let history = projection
            .stream
            .snapshot_history(&RenderStore::default())?;
        // A producer can be between emit() and refresh_preview(). Its capture
        // belongs to the old frame and is already included in this snapshot.
        let mut captured = self.pending_transcript.lock();
        if !captured.is_empty() {
            let _ = self.updates.send(ShellUpdate::PresentationFrame {
                lines: Vec::new(),
                transcript: std::mem::take(&mut *captured),
            });
        }
        let guard = self.replay_queue.begin(&self.updates)?;
        Ok((history, guard))
    }

    pub fn committed_stream_history(
        &self,
    ) -> Result<crate::interfaces::cli::ui::agent::render_store::RenderStore, String> {
        use crate::interfaces::cli::ui::agent::render_store::RenderStore;
        let projection = self.run.projector.projection.lock();
        projection.stream.snapshot_history(&RenderStore::default())
    }
    /// Keep archive I/O off the terminal's input/render loop. Do not hold
    /// the projection lock over either the save or Markdown rendering.
    pub async fn show_compression_marker(&self, session: &SharedSession, summary: &str) {
        use crate::{
            core::models::archive::PayloadMapping,
            interfaces::cli::ui::agent::{
                render_store::{RenderItem, RenderStore},
                replay::compression_marker,
            },
        };
        let timestamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        let (id, archiver) = {
            let session = session.lock();
            (session.id.clone(), session.archive_payloads.clone())
        };
        let projection = &self.run.projector.projection;
        let (original, diagnostics) = {
            let mut projection = projection.lock();
            projection.render_store.items.push(RenderItem {
                kind: "compressed".into(),
                payload: PayloadMapping::Resident(
                    serde_json::json!({"summary":summary})
                        .as_object()
                        .unwrap()
                        .clone(),
                ),
                ts: timestamp,
            });
            (
                projection.render_store.items.clone(),
                projection.diagnostics.clone(),
            )
        };
        if let Some(archive) = archiver {
            let mut snapshot = RenderStore {
                items: original.clone(),
                archive_session: None,
            };
            match snapshot
                .archive(Arc::new(move |payloads| archive(&id, payloads)))
                .await
            {
                Ok(()) => {
                    let mut projection = projection.lock();
                    let store = &mut projection.render_store;
                    for ((current, original), saved) in
                        store.items.iter_mut().zip(&original).zip(snapshot.items)
                    {
                        if current.ts == original.ts
                            && current.kind == original.kind
                            && current.payload == original.payload
                        {
                            current.payload = saved.payload;
                        }
                    }
                    store.archive_session = snapshot.archive_session;
                }
                Err(error) => {
                    if let Some(sink) = diagnostics {
                        sink.record(
                            "debug",
                            "ui.replay.archive_failed",
                            "Could not archive terminal replay",
                            serde_json::json!({"error":error,"error_type":"OSError"})
                                .as_object()
                                .unwrap(),
                        );
                    }
                }
            }
        }
        let (settings, summary, width) = (
            self.run.settings.clone(),
            summary.to_owned(),
            term_size().0.max(1) as usize,
        );
        match tokio::task::spawn_blocking(move || {
            use_ui_settings(settings, || compression_marker(&summary, timestamp, width))
        })
        .await
        {
            Ok(lines) => {
                let _ = self.updates.send(ShellUpdate::StaticLines(lines));
            }
            Err(error) => log::warn!("Could not render terminal compression marker: {error}"),
        }
    }
    pub(crate) fn resume_workers(&self, session: &SharedSession, context: &SharedContext) -> bool {
        let projection = self.run.projector.projection.lock();
        if projection.subagents.is_empty()
            || !projection
                .session
                .as_ref()
                .is_some_and(|s| Arc::ptr_eq(s, session))
            || !self
                .run
                .context
                .as_ref()
                .is_some_and(|c| c.ptr_eq(&Arc::downgrade(context)))
        {
            return false;
        }
        self.emitted_text.store(false, Ordering::Release);
        true
    }
    pub fn has_printed_response(&self) -> bool {
        self.emitted_text.load(Ordering::Acquire)
    }
    pub fn clear_live(&self) {
        let plan = use_ui_settings(self.run.settings.clone(), || {
            self.run
                .projector
                .projection
                .lock()
                .dynamic
                .get(_PLAN_ZONE)
                .map(|render| render())
                .unwrap_or_default()
        });
        self.publish_preview(plan);
    }

    fn publish_preview(&self, lines: Vec<ratatui::text::Line<'static>>) {
        let mut captured = self.pending_transcript.lock();
        let transcript = std::mem::take(&mut *captured);
        // A live-only tick remains a projection update. If static output
        // arrived, commit it atomically with the replacement preview so the
        // terminal never redraws a duplicate block in the scrollback.
        let update = if transcript.is_empty() {
            ShellUpdate::ProjectedLines(lines)
        } else {
            ShellUpdate::PresentationFrame { lines, transcript }
        };
        self.replay_queue.publish(&self.updates, update);
    }
}
impl EventSink for TerminalPresentation {
    fn emit(&self, event: &AgentEvent) {
        if let Some(observer) = self.route_observer.lock().as_ref() {
            observer.observe(event);
        }
        self.sync_preview();
        self.run.emit(event);
        self.refresh_preview();
    }
}
impl TerminalPresentation {
    pub(crate) fn bind_route_observer(&self, observer: super::activity_display::RouteObserver) {
        *self.route_observer.lock() = Some(observer);
    }

    pub fn refresh_preview(&self) {
        self.sync_preview();
        use_ui_settings(self.run.settings.clone(), || {
            let mut projection = self.run.projector.projection.lock();
            if let Some(flag) = self.plan_expansion.lock().as_ref() {
                let expanded = flag.load(Ordering::Acquire);
                if projection.plan_panel.as_ref().is_some_and(|panel| {
                    panel.expanded != expanded
                        && panel.plan.as_ref().is_some_and(|plan| !plan.is_complete())
                }) {
                    super::super::ui::agent::plan_view::toggle_plan(&mut projection, true);
                }
            }
            let width = term_size().0.max(1) as usize;
            let presenter = self.run.projector.presenter.lock();
            let current_keys = projection
                .subagents
                .values()
                .flat_map(|(tracker, _, _)| tracker.lock().row_keys.clone())
                .chain(presenter.views.keys().map(|id| format!("background-{id}")))
                .collect::<Vec<_>>();
            let bound = presenter.processes.is_some();
            drop(presenter);
            let changed = {
                let mut previous = self.activity_keys.lock();
                if previous.as_ref() == Some(&current_keys)
                    || (!bound && previous.is_none() && current_keys.is_empty())
                {
                    false
                } else {
                    *previous = Some(current_keys);
                    true
                }
            };
            if changed {
                let specs = activity_rows(&projection, &self.run.projector, &self.updates);
                let _ = self.updates.send(ShellUpdate::ActivityRows(specs));
            }
            // Worker and process activity is drawn below the input, not in
            // the transient response region above it.
            let mut lines = projection
                .dynamic
                .iter()
                .filter(|(key, _)| key.as_str() != "plan" && !key.starts_with("background-"))
                .flat_map(|(_, render)| render())
                .collect::<Vec<_>>();
            if projection.stream.dynamic || projection.stream.block_streamer.has_active() {
                lines.extend(projection.stream._live_renderable(width));
            }
            let mut animation = None;
            if let Some(round) = projection.working.as_mut().filter(|round| round.active) {
                if lines.last().is_some_and(|line| {
                    line.spans
                        .iter()
                        .any(|span| !span.content.trim().is_empty())
                }) {
                    lines.push(ratatui::text::Line::default());
                }
                round.context = self.run.context.as_ref().and_then(Weak::upgrade);
                let (header, shimmer) = round.frame(false);
                animation = shimmer.map(|wave| ShellUpdate::WorkingShimmer(lines.len(), wave));
                lines.extend(header);
                round.context = None;
            }
            if let Some(render) = projection.dynamic.get("plan") {
                if projection
                    .working
                    .as_ref()
                    .is_some_and(|round| round.active)
                    && !lines.is_empty()
                {
                    lines.push(ratatui::text::Line::default());
                }
                lines.extend(render());
            }
            self.publish_preview(lines);
            if let Some(animation) = animation {
                // Use the same ordered replay queue as the owning preview.
                self.replay_queue.publish(&self.updates, animation);
            }
            let has_static = projection
                .render_store
                .items
                .iter()
                .any(|item| item.kind == "assistant");
            if has_static {
                self.emitted_text.store(true, Ordering::Release);
            }
        });
    }
}

/// Build dynamic compact-row callbacks. Weak senders prevent the terminal from
/// retaining its own update queue merely because an activity row is visible.
pub fn activity_rows(
    projection: &CliAgentProjection,
    owner: &ProjectionEventSink,
    updates: &mpsc::UnboundedSender<ShellUpdate>,
) -> Vec<ActivityRowSpec> {
    let mut specs = Vec::new();
    for (run_id, (tracker, buffers, _)) in &projection.subagents {
        let tracker = tracker.lock();
        if !tracker.running {
            continue;
        }
        if tracker.phased {
            let (Some(key), source) = (tracker.row_keys.first(), Arc::downgrade(&owner.projection))
            else {
                continue;
            };
            let (for_open, for_cancel) = (source.clone(), source.clone());
            let (id, open_id, cancel_id) = (run_id.clone(), run_id.clone(), run_id.clone());
            let channel = updates.downgrade();
            let diagnostics = tracker.diagnostics.clone();
            specs.push(ActivityRowSpec {
                key: key.clone(),
                kind: "agent",
                summary_count: buffers.len().max(1),
                animated: true,
                label: Box::new(move || {
                    source
                        .upgrade()
                        .and_then(|owner| {
                            let p = owner.lock();
                            p.subagents
                                .get(&id)
                                .map(|(tracker, _, _)| tracker.lock().row_label())
                        })
                        .unwrap_or_default()
                }),
                open: Box::new(move || {
                    if let Some(owner) = for_open.upgrade() {
                        if let Some(view) = LiveActivityOverlay::swarm(&owner, &open_id) {
                            crate::interfaces::cli::ui::agent::subagent_view::enqueue_activity_overlay(
                                &channel, view, diagnostics.as_deref(), true,
                            );
                        }
                    }
                }),
                cancel: Some(Box::new(move || {
                    for_cancel.upgrade().is_some_and(|owner| {
                        let p = owner.lock();
                        p.subagents
                            .get(&cancel_id)
                            .is_some_and(|(tracker, _, _)| tracker.lock().cancel_all())
                    })
                })),
            });
        } else {
            for (key, buffer) in tracker.row_keys.iter().zip(buffers) {
                let (label, open, cancel) = (buffer.clone(), buffer.clone(), buffer.clone());
                let channel = updates.downgrade();
                let diagnostics = tracker.diagnostics.clone();
                specs.push(ActivityRowSpec {
                    key: key.clone(),
                    kind: "agent",
                    summary_count: 1,
                    animated: true,
                    label: Box::new(move || SubagentTracker::worker_label(&label.lock())),
                    open: Box::new(move || {
                        crate::interfaces::cli::ui::agent::subagent_view::enqueue_activity_overlay(
                            &channel,
                            LiveActivityOverlay::worker(open.clone()),
                            diagnostics.as_deref(),
                            false,
                        );
                    }),
                    cancel: Some(Box::new(move || cancel.lock().request_cancel())),
                });
            }
        }
    }
    for (id, view) in &owner.presenter.lock().views {
        let (job, open, cancel) = (view.job.clone(), view.clone(), view.clone());
        let channel = updates.downgrade();
        specs.push(ActivityRowSpec {
            key: format!("background-{id}"),
            kind: "task",
            summary_count: 1,
            animated: true,
            label: Box::new(move || {
                BackgroundTaskView::label(&job.lock(), term_size().0.max(1) as usize)
            }),
            open: Box::new(move || {
                if let Some(channel) = channel.upgrade() {
                    if let Some(view) = open.open() {
                        let _ = channel.send(ShellUpdate::ActivityOverlay(Box::new(view)));
                    }
                }
            }),
            cancel: Some(Box::new(move || cancel.cancel())),
        });
    }
    specs
}

#[cfg(test)]
mod stream_replay_tests {
    use super::*;

    #[test]
    fn replay_keeps_two_theme_changes_and_finish_in_fifo_order() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let queue = ReplayQueue::default();
        let send = |text: &str| queue.publish(&tx, ShellUpdate::Append(text.into()));
        send("A");
        let first = queue.begin(&tx).unwrap();
        send("B");
        tx.send(ShellUpdate::ReplaceTranscript(vec!["A".into()]))
            .unwrap();
        drop(first);
        let second = queue.begin(&tx).unwrap();
        send("C");
        send("finish");
        tx.send(ShellUpdate::ReplaceTranscript(vec!["A".into(), "B".into()]))
            .unwrap();
        drop(second);
        let mut visible = Vec::new();
        while let Ok(update) = rx.try_recv() {
            match update {
                ShellUpdate::ReplaceTranscript(history) => visible = history,
                ShellUpdate::Append(text) => visible.push(text),
                _ => panic!("unexpected replay output"),
            }
        }
        assert_eq!(visible, ["A", "B", "C", "finish"]);
    }

    #[test]
    fn aborted_replay_does_not_consume_the_live_stream() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let queue = ReplayQueue::default();
        {
            let _replay = queue.begin(&tx).unwrap();
            queue.publish(&tx, ShellUpdate::Append("kept".into()));
            assert!(rx.try_recv().is_err());
        }
        assert!(matches!(rx.try_recv(), Ok(ShellUpdate::Append(line)) if line == "kept"));
        assert!(rx.try_recv().is_err());
    }
}
