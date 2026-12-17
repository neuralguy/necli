use super::git_status::{build_status_line_for_selection, StatusState};
use crate::{
    application::{
        frontend::{contracts::FrontendAgentRun, runtime::FrontendRuntimeService},
        providers::service::ProviderService,
        sessions::{service::SharedSession, session::Session},
    },
    core::{
        models::{agent::ModelSelection, events::AgentEvent},
        ports::{diagnostics::DiagnosticSink, model::ModelConversation, settings::SettingsPort},
    },
    interfaces::{
        cli::ui::{
            notifications::DesktopNotifications,
            shell::ShellUpdate,
            terminal_title::{
                session_title, set_activity_status as remember_activity, set_terminal_title,
            },
        },
        shared::localization::Localization,
    },
};
use parking_lot::Mutex;
use serde_json::json;
use std::{
    sync::{Arc, Weak},
    time::Instant,
};
use tokio::sync::mpsc::UnboundedSender;

/// Scoped counterpart of the terminal busy context manager. No task is
/// spawned: the shared shell ticker owns the spinner until this guard drops.
pub(crate) struct Busy<'a>(&'a dyn super::definitions::contracts::CommandUi);
impl Drop for Busy<'_> {
    fn drop(&mut self) {
        self.0.dynamic_line("busy", None);
    }
}
pub(crate) fn busy(ui: &dyn super::definitions::contracts::CommandUi, label: String) -> Busy<'_> {
    ui.dynamic_line("busy", Some(label));
    Busy(ui)
}
pub(crate) fn busy_frame(
    label: &str,
    settings: &dyn SettingsPort,
    elapsed: std::time::Duration,
) -> ratatui::text::Text<'static> {
    use ratatui::{
        style::Stylize,
        text::{Line, Span, Text},
    };
    // The bundled Rich spinner ("dots") advances once every 80 ms.
    let tick = (elapsed.as_millis() / 80) as usize;
    let frame = super::menus::_style::spinner_symbol(settings, tick);
    let ink = super::super::ui::overlays::color_role(settings, "info").bold();
    Text::from(Line::from(vec![
        Span::styled(frame, ink),
        Span::raw(format!(" {label}")),
    ]))
}

pub fn set_activity_status(
    run: &dyn FrontendAgentRun,
    status: &str,
    settings: &dyn SettingsPort,
    diagnostics: &dyn DiagnosticSink,
) {
    let title = run
        .session()
        .map(|session| session.lock().title.clone())
        .unwrap_or_default();
    let icons = settings.get("activity_icons", json!({}));
    match session_title(
        &title,
        Some(remember_activity(status)),
        &Localization::new(settings),
        icons.as_object().unwrap_or(&Default::default()),
        &run.working_directory(),
    ) {
        Ok(title) => set_terminal_title(&title, diagnostics),
        Err(error) => diagnostics.record(
            "error",
            "terminal.activity_failed",
            "Terminal activity status update failed",
            json!({"error":error}).as_object().unwrap(),
        ),
    }
}

pub fn turn_paused_for_background(run: &dyn FrontendAgentRun, cancelled: bool) -> bool {
    !cancelled && run.context().lock().waiting_for_background
}
pub fn turn_activity_outcome(waiting: bool, cancelled_or_failed: bool) -> &'static str {
    if cancelled_or_failed {
        "idle"
    } else if waiting {
        "waiting"
    } else {
        "done"
    }
}
pub fn should_notify_turn_done(context: &crate::application::agent::context::AgentContext) -> bool {
    !context.waiting_for_background && !context.has_running_subagents()
}
pub fn notify_turn_done(
    run: &dyn FrontendAgentRun,
    notice: &DesktopNotifications,
    elapsed: Option<f64>,
    focused: bool,
    cancelled: bool,
) {
    notify_turn_done_with(
        run,
        &crate::application::diagnostics::NullDiagnosticSink,
        elapsed,
        focused,
        cancelled,
        |elapsed, focused, cancelled| {
            notice.notify_turn_finished(elapsed, focused, Instant::now(), cancelled, false);
            Ok(())
        },
    );
}

pub fn notify_turn_done_with(
    run: &dyn FrontendAgentRun,
    diagnostics: &dyn DiagnosticSink,
    elapsed: Option<f64>,
    focused: bool,
    cancelled: bool,
    notify: impl FnOnce(Option<f64>, bool, bool) -> Result<(), String>,
) {
    let context = run.context();
    let finished = should_notify_turn_done(&context.lock());
    if !finished {
        return;
    }
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        notify(elapsed, focused, cancelled)
    }))
    .unwrap_or_else(|_| Err("Notification callback panicked".into()));
    if let Err(error) = result {
        diagnostics.record(
            "debug",
            "terminal.notification_failed",
            "Desktop notification failed",
            json!({"error":error}).as_object().unwrap(),
        );
    }
}

/// A terminal header reads only the winning route reported by the main turn.
pub(crate) struct RouteHeader {
    state: Mutex<RouteHeaderState>,
    repaint: Arc<tokio::sync::Notify>,
}
#[derive(Default)]
struct RouteHeaderState {
    turn: u64,
    revision: u64,
    selected: Option<RouteWitness>,
}
#[derive(Clone)]
struct RouteWitness {
    owner: Weak<Mutex<Session>>,
    conversation: Weak<dyn ModelConversation>,
    router: String,
    provider: String,
    model: String,
}
pub(crate) struct RouteObserver {
    header: Weak<RouteHeader>,
    run: Weak<dyn FrontendAgentRun>,
    owner: Weak<Mutex<Session>>,
    turn: u64,
}

impl RouteHeader {
    pub(crate) fn new(repaint: Arc<tokio::sync::Notify>) -> Self {
        Self {
            state: Mutex::default(),
            repaint,
        }
    }

    pub(crate) fn begin(
        self: &Arc<Self>,
        run: &Arc<dyn FrontendAgentRun>,
        session: &SharedSession,
    ) -> RouteObserver {
        let turn = {
            let mut state = self.state.lock();
            state.turn = state.turn.wrapping_add(1);
            state.revision = state.revision.wrapping_add(1);
            state.turn
        };
        self.repaint.notify_one();
        RouteObserver {
            header: Arc::downgrade(self),
            run: Arc::downgrade(run),
            owner: Arc::downgrade(session),
            turn,
        }
    }

    fn snapshot(
        &self,
        run: &dyn FrontendAgentRun,
        session: &SharedSession,
        selection: &ModelSelection,
    ) -> (u64, Option<RouteWitness>) {
        let conversation = run.conversation();
        let state = self.state.lock();
        let witness = state
            .selected
            .as_ref()
            .filter(|w| {
                selection.provider_id == "routers"
                    && selection.model_id == w.router
                    && w.owner.ptr_eq(&Arc::downgrade(session))
                    && w.conversation.ptr_eq(&Arc::downgrade(&conversation))
            })
            .cloned();
        (state.revision, witness)
    }
}
impl RouteObserver {
    pub(crate) fn observe(&self, event: &AgentEvent) {
        let AgentEvent::RoundProgressEvent(event) = event else {
            return;
        };
        if event.kind != "model" || event.provider_id.is_empty() {
            return;
        }
        let (Some(header), Some(run), Some(owner)) = (
            self.header.upgrade(),
            self.run.upgrade(),
            self.owner.upgrade(),
        ) else {
            return;
        };
        if !run
            .session()
            .is_some_and(|session| Arc::ptr_eq(&session, &owner))
        {
            return;
        }
        let selected = if event.router_id.is_empty() {
            // A live model switch clears the preceding winner.
            None
        } else {
            let active = run.model();
            if event.model.is_empty()
                || active.provider_id != "routers"
                || active.model_id != event.router_id
            {
                return;
            }
            Some(RouteWitness {
                owner: self.owner.clone(),
                conversation: Arc::downgrade(&run.conversation()),
                router: event.router_id.clone(),
                provider: event.provider_id.clone(),
                model: event.model.clone(),
            })
        };
        {
            let mut state = header.state.lock();
            if state.turn != self.turn {
                return;
            }
            state.selected = selected;
            state.revision = state.revision.wrapping_add(1);
        }
        header.repaint.notify_one();
    }
}

#[cfg(test)]
#[tokio::test]
async fn router_retains_account_until_next_winner() {
    use crate::application::frontend::contracts::AgentRunOptions;
    use crate::bootstrap::{
        headless_root::create_runtime_composition, integrations::create_integration_service,
    };
    use crate::core::models::agent_events::RoundProgressEvent;
    use crate::infrastructure::configuration::settings::SettingsAdapter;

    let c = create_runtime_composition(
        Arc::new(SettingsAdapter::default()),
        Arc::new(|r| create_integration_service(r)),
        None,
    );
    let session = Arc::new(Mutex::new(c.container.session_service.create(".").unwrap()));
    let run: Arc<dyn FrontendAgentRun> = c
        .container
        .create_agent_run(AgentRunOptions {
            session: Some(session.clone()),
            provider_id: "routers".into(),
            model_id: "fast".into(),
            api_session: Some(Arc::new(Mutex::new((c.make_api_session)("mock", "model")))),
            ..Default::default()
        })
        .unwrap();
    let header = Arc::new(RouteHeader::new(Default::default()));
    let event = |id: &str| {
        AgentEvent::from(RoundProgressEvent {
            kind: "model".into(),
            model: "gpt".into(),
            router_id: "fast".into(),
            provider_id: id.into(),
            ..Default::default()
        })
    };
    let account = || {
        header
            .snapshot(run.as_ref(), &session, &run.model())
            .1
            .map(|w| w.provider)
    };

    let first = header.begin(&run, &session);
    assert_eq!(account(), None);
    first.observe(&event("one"));
    assert_eq!(account().as_deref(), Some("one"));
    let next = header.begin(&run, &session);
    first.observe(&event("late"));
    assert_eq!(account().as_deref(), Some("one"));
    next.observe(&event("two"));
    assert_eq!(account().as_deref(), Some("two"));
    let other = Arc::new(Mutex::new(c.container.session_service.create(".").unwrap()));
    assert!(header
        .snapshot(run.as_ref(), &other, &run.model())
        .1
        .is_none());
}

#[allow(clippy::too_many_arguments)]
pub fn refresh_status(
    run: &dyn FrontendAgentRun,
    _runtime: &FrontendRuntimeService,
    providers: &ProviderService,
    settings: Arc<dyn SettingsPort>,
    diagnostics: Arc<dyn DiagnosticSink>,
    output: &UnboundedSender<ShellUpdate>,
    extra: &str,
) {
    refresh_status_with_route(run, providers, settings, diagnostics, output, extra, None);
}

pub(crate) fn refresh_status_with_route(
    run: &dyn FrontendAgentRun,
    providers: &ProviderService,
    settings: Arc<dyn SettingsPort>,
    diagnostics: Arc<dyn DiagnosticSink>,
    output: &UnboundedSender<ShellUpdate>,
    extra: &str,
    header: Option<&RouteHeader>,
) {
    let Some(session) = run.session() else {
        return;
    };
    let selection = run.model();
    let route = header.map(|header| header.snapshot(run, &session, &selection));
    let winner = route.as_ref().and_then(|(_, route)| route.as_ref());
    let routed_provider =
        winner.map(|w| (Some(session.clone()), w.router.clone(), w.provider.clone()));
    let directory = run.working_directory();
    let workdir = directory.to_string_lossy();
    let model = if selection.display_name.is_empty() {
        &selection.model_id
    } else {
        &selection.display_name
    };
    let state = StatusState {
        session: &session,
        settings,
        providers,
        diagnostics: diagnostics.clone(),
        cur_model: model,
        workdir: Some(&workdir),
        routed_provider: routed_provider.as_ref(),
        context_ratio: None,
        columns: crossterm::terminal::size()
            .ok()
            .map(|(width, _)| usize::from(width)),
    };
    match build_status_line_for_selection(
        &state,
        extra,
        &selection,
        winner.map(|w| w.model.as_str()),
    ) {
        Ok(line) => {
            let still_active = run
                .session()
                .is_some_and(|current| Arc::ptr_eq(&current, &session))
                && run.model() == selection
                && header
                    .zip(route.as_ref())
                    .is_none_or(|(header, (revision, _))| {
                        header.state.lock().revision == *revision
                    });
            if still_active {
                let _ = output.send(ShellUpdate::Status(line));
            }
        }
        Err(error) => diagnostics.record(
            "warning",
            "terminal.status_failed",
            "Terminal status update failed",
            json!({"error":error}).as_object().unwrap(),
        ),
    }
}

pub fn refresh_queue_view(
    queue: &crate::interfaces::shared::agent_queue::AgentQueue,
    updates: &UnboundedSender<ShellUpdate>,
) {
    let _ = updates.send(ShellUpdate::Queued(
        queue.pending_message_texts(),
        queue.status_text(),
    ));
}

pub fn log_task_error(
    diagnostics: &dyn DiagnosticSink,
    updates: &UnboundedSender<ShellUpdate>,
    name: &str,
    error: Option<&str>,
) {
    if let Some(error) = error {
        diagnostics.record(
            "warning",
            "terminal.task_failed",
            "Detached terminal task failed",
            json!({"error":error,"task_name":name}).as_object().unwrap(),
        );
        let _ = updates.send(ShellUpdate::Append(format!("Task {name} failed: {error}")));
    }
}

/// Ctrl+O always changes the invocation's preview mode. Empty history is
/// specifically meaningful while the first tool stream is still arriving.
pub fn toggle_preview(
    expanded: &std::sync::atomic::AtomicBool,
    diagnostics: &dyn DiagnosticSink,
    item_count: usize,
) -> bool {
    let next = !expanded.fetch_xor(true, std::sync::atomic::Ordering::AcqRel);
    diagnostics.record(
        "debug",
        "terminal.replay_toggle",
        "Tool preview toggled",
        json!({"expanded":next,"item_count":item_count})
            .as_object()
            .unwrap(),
    );
    next
}

/// Re-render recent visible history with the active preview budget. The save
/// format and model conversation are not changed by a display-only replay.
pub fn preview_replay(
    store: &crate::interfaces::cli::ui::agent::render_store::RenderStore,
    settings: Arc<dyn SettingsPort>,
    expanded: bool,
    width: usize,
) -> Result<Vec<String>, String> {
    use crate::interfaces::cli::ui::{
        agent::replay::replay, configuration::legacy_read::use_ui_settings,
    };
    let options = replay_options(settings.as_ref(), expanded, width);
    use_ui_settings(settings, || {
        let mut blocks = vec![];
        replay(store, &options, |body| blocks.push(body))?;
        Ok(blocks)
    })
}

fn replay_options(
    settings: &dyn SettingsPort,
    expanded: bool,
    width: usize,
) -> crate::interfaces::cli::ui::agent::replay::ReplayOptions {
    let (key, fallback) = if expanded {
        ("limits.expanded_replay_chars", 500_000)
    } else {
        ("limits.compact_replay_chars", 100_000)
    };
    let max_chars = settings
        .get(key, fallback.into())
        .as_u64()
        .and_then(|v| usize::try_from(v).ok())
        .unwrap_or(fallback as usize);
    crate::interfaces::cli::ui::agent::replay::ReplayOptions {
        width: width.max(1),
        expand: expanded,
        max_chars: Some(max_chars),
        ..Default::default()
    }
}
pub(crate) fn preview_replay_owned(
    store: &crate::interfaces::cli::ui::agent::render_store::RenderStore,
    settings: Arc<dyn SettingsPort>,
    expanded: bool,
    width: usize,
    clipboard_dir: Option<&std::path::Path>,
) -> Vec<crate::interfaces::cli::ui::transcript_links::TranscriptBlock> {
    use crate::interfaces::cli::ui::{
        agent::replay::replay_owned, configuration::legacy_read::use_ui_settings,
    };
    let options = replay_options(settings.as_ref(), expanded, width);
    use_ui_settings(settings, || replay_owned(store, &options, clipboard_dir))
}
