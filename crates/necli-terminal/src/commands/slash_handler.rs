use super::definitions::contracts::{CommandContext, SlashResult};
use crate::{
    application::{
        agent::{
            lifecycle_operations::stop_background_subagent_tasks, requests::AgentRunRequest,
            working::finish_working_round,
        },
        frontend::{contracts::FrontendAgentRun, maintenance::FrontendMaintenanceService},
        prompts::runtime_events::format_runtime_event,
    },
    core::{
        models::{agent::UserRequest, events::AgentEvent},
        ports::{events::EventSink, frontend_settings::PermissionSettings, settings::SettingsPort},
    },
    interfaces::cli::ui::{
        shell::ShellUpdate,
        shell_output::{MascotRequest, MascotUpdate},
    },
    resources::prompts::session::REFLECT_PROMPT,
};
use serde_json::json;
use std::sync::Arc;
use tokio::sync::mpsc;

#[derive(Default)]
pub struct PokeState {
    generation: u64,
    task: Option<tokio::task::JoinHandle<()>>,
    history: Vec<(String, String)>,
    has_display: bool,
}
impl PokeState {
    pub fn reset(&mut self) -> bool {
        self.generation = self.generation.wrapping_add(1);
        if let Some(task) = self.task.take() {
            task.abort();
        }
        self.history.clear();
        std::mem::take(&mut self.has_display)
    }
    pub fn history(&self) -> &[(String, String)] {
        &self.history
    }
}

impl Drop for PokeState {
    fn drop(&mut self) {
        if let Some(task) = self.task.take() {
            task.abort();
        }
    }
}

/// Bind only provider retry events to the question that produced them.
pub struct PokeRetrySink {
    request: MascotRequest,
    updates: mpsc::WeakUnboundedSender<ShellUpdate>,
}
impl PokeRetrySink {
    pub fn new(request: MascotRequest, updates: &mpsc::UnboundedSender<ShellUpdate>) -> Self {
        Self {
            request,
            updates: updates.downgrade(),
        }
    }
}
impl EventSink for PokeRetrySink {
    fn emit(&self, event: &AgentEvent) {
        let AgentEvent::ModelRetryScheduled(retry) = event else {
            return;
        };
        if let Some(channel) = self.updates.upgrade() {
            let error = retry.error_name.as_deref().unwrap_or(&retry.error);
            let _ = channel.send(ShellUpdate::Mascot(MascotUpdate::Retry {
                request: self.request.clone(),
                attempt: retry.attempt,
                total: retry.total,
                error: crate::infrastructure::configuration::logger::_redact_sensitive_text(error),
            }));
        }
    }
}

pub type PokeRunner = Arc<
    dyn Fn(String, String) -> futures::future::BoxFuture<'static, Result<(String, String), String>>
        + Send
        + Sync,
>;
tokio::task_local! {
    static POKE_EVENTS: Arc<dyn crate::core::ports::events::EventSink>;
}

pub fn active_poke_event_sink() -> Option<Arc<dyn crate::core::ports::events::EventSink>> {
    POKE_EVENTS.try_with(Arc::clone).ok()
}

pub struct SlashState {
    pub plan_expansion: Arc<std::sync::atomic::AtomicBool>,
    pub mascot_hooks: Option<super::super::ui::mascot_hooks::SharedMascotHooks>,
    pub expanded_preview: Arc<std::sync::atomic::AtomicBool>,
    pub active_preview: parking_lot::Mutex<
        Option<std::sync::Weak<super::agent_presentation::TerminalPresentation>>,
    >,

    pub processes: Arc<dyn crate::core::ports::background::BackgroundProcessControl>,
    pub background: Arc<dyn crate::core::ports::background::BackgroundManager>,
    pub background_resume_blocked: std::sync::atomic::AtomicBool,
    pub run: Arc<dyn FrontendAgentRun>,
    pub permissions: Arc<dyn PermissionSettings>,
    pub maintenance: FrontendMaintenanceService,
    pub updates: mpsc::UnboundedSender<ShellUpdate>,
    pub poke: PokeRunner,
    pub poke_state: Arc<parking_lot::Mutex<PokeState>>,
}

/// Apply a summary supplied by the active agent; keep its current native
/// call batch so the next provider request can match every result by ID.
pub async fn compress_active_history(
    run: Arc<dyn FrontendAgentRun>,
    sessions: &crate::application::frontend::session_service::FrontendSessionService,
    text: &str,
) -> Result<(crate::application::sessions::service::SharedSession, String), String> {
    use crate::application::frontend::contracts::api_session;
    let session = run.session().ok_or("No active terminal session")?;
    let (model, pending) = {
        let api = api_session(run.conversation().as_ref())?;
        let api = api.lock();
        let pending = api
            .messages
            .last()
            .filter(|message| !message.tool_calls.is_empty())
            .cloned()
            .into_iter()
            .collect();
        (api.selection.model_id.clone(), pending)
    };
    // The tool already runs under the current turn lock. Do not reacquire it.
    let saved = sessions
        .compress(run, session, text, &model, None, pending)
        .await?;
    let summary = saved
        .lock()
        .latest_compression()
        .ok_or("Missing compression record")?
        .summary
        .clone();
    Ok((saved, summary))
}

pub fn install_history_compressor(state: &Arc<SlashState>) {
    let state_ref = Arc::downgrade(state);
    state.run.context().lock().history_compressor = Some(Arc::new(move |text| {
        let state_ref = state_ref.clone();
        Box::pin(async move {
            let state = state_ref.upgrade().ok_or("Terminal session closed")?;
            let sessions = &state.maintenance.session_service;
            let (session, summary) =
                match compress_active_history(state.run.clone(), sessions, &text).await {
                    Ok(value) => value,
                    Err(error) => {
                        if let Some(sink) = state.run.context().lock().diagnostics.clone() {
                            sink.record(
                                "warning",
                                "terminal.compress_persist_failed",
                                "Compression was not saved; history retained",
                                json!({"error":error}).as_object().unwrap(),
                            );
                        }
                        let _ = state.updates.send(ShellUpdate::StaticLines(vec![
                            ratatui::text::Line::raw(format!("  {error}")),
                        ]));
                        return Ok(None);
                    }
                };
            let presentation = state
                .active_preview
                .lock()
                .as_ref()
                .and_then(std::sync::Weak::upgrade);
            if let Some(presentation) = presentation {
                presentation
                    .show_compression_marker(&session, &summary)
                    .await;
            }
            Ok(Some(summary))
        })
    }));
}

fn squash(text: &str, limit: usize) -> String {
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() <= limit {
        return text;
    }
    let prefix = text.chars().take(limit).collect::<String>();
    format!(
        "{}…",
        prefix
            .rsplit_once(' ')
            .map_or(prefix.as_str(), |(left, _)| left)
    )
}
fn poke_context(
    session: &crate::application::sessions::session::Session,
    history: &[(String, String)],
) -> Result<String, String> {
    let mut sections = Vec::new();
    if !history.is_empty() {
        let previous = history
            .iter()
            .map(|(question, answer)| format!("- User: {question}\n  You: {answer}"))
            .collect::<Vec<_>>()
            .join("\n");
        sections.push(format!("Your previous replies to the user:\n{previous}"));
    }
    let users = session
        .messages
        .iter()
        .enumerate()
        .rev()
        .filter(|(_, m)| m.role == "user")
        .take(5)
        .map(|(i, _)| i)
        .collect::<Vec<_>>();
    let users = users.into_iter().rev().collect::<Vec<_>>();
    let mut recent = Vec::new();
    for (pos, &index) in users.iter().enumerate() {
        let end = users
            .get(pos + 1)
            .copied()
            .unwrap_or(session.messages.len());
        let user = squash(&session.messages[index].content()?, 200);
        let assistant = session.messages[index + 1..end]
            .iter()
            .rev()
            .find(|m| m.role == "assistant")
            .map(|m| m.content())
            .transpose()?
            .map(|s| squash(&s, 500))
            .unwrap_or_default();
        recent.push(if assistant.is_empty() {
            format!("- User: {user}")
        } else {
            format!("- User: {user}\n  Main agent: {assistant}")
        });
    }
    if !recent.is_empty() {
        sections.push(format!(
            "Recent exchanges from the main conversation:\n{}",
            recent.join("\n")
        ));
    }
    Ok(sections.join("\n\n"))
}

fn start_poke(
    question: String,
    context: &CommandContext,
    state: &SlashState,
) -> Result<(), String> {
    if state.mascot_hooks.is_none()
        && !context
            .settings
            .get("mascot.enabled", true.into())
            .as_bool()
            .unwrap_or(false)
    {
        let warning = crate::interfaces::cli::ui::configuration::themes::t(
            "warning",
            Some(context.settings.as_ref()),
        )
        .unwrap_or_else(|_| "#F2C878".into());
        // The reference presents this notice as a literal string in the
        // shell, including the Rich markup, and never launches a request.
        context.ui.notice(format!(
            "  [{warning}]Mascot helper is not available[/{warning}]"
        ));
        return Ok(());
    }
    if question.is_empty() {
        let _ = state
            .updates
            .send(ShellUpdate::MascotHint(context.tr("poke.empty_question")));
        return Ok(());
    }
    let owner = state.poke_state.clone();
    let mut current = owner.lock();
    let source = poke_context(&context.session.lock(), &current.history)?;
    if let Some(task) = current.task.take() {
        task.abort();
    }
    current.generation = current.generation.wrapping_add(1);
    let request = MascotRequest {
        generation: current.generation,
        question,
    };
    let phrase = state
        .mascot_hooks
        .as_ref()
        .and_then(|hooks| hooks.lock().poke_thinking())
        .unwrap_or_else(|| "Thinking".into());
    if state
        .updates
        .send(ShellUpdate::Mascot(MascotUpdate::Started {
            request: request.clone(),
            phrase,
        }))
        .is_err()
    {
        return Ok(());
    }
    current.has_display = true;
    let run = state.poke.clone();
    let settings = context.settings.clone();
    let diagnostics = context.diagnostics.clone();
    let child_owner = Arc::downgrade(&owner);
    let retry = Arc::new(PokeRetrySink::new(request.clone(), &state.updates));
    let updates = state.updates.downgrade();
    // Register the spawned handle before releasing the generation lock. A
    // ready response cannot leave a completed handle installed afterward.
    current.task = Some(tokio::spawn(async move {
        use crate::{
            infrastructure::configuration::logger::_redact_sensitive_text,
            interfaces::shared::localization::Localization,
        };
        let result = POKE_EVENTS
            .scope(retry, async { run(request.question.clone(), source).await })
            .await;
        let (Some(owner), Some(updates)) = (child_owner.upgrade(), updates.upgrade()) else {
            return;
        };
        let mut current = owner.lock();
        if current.generation != request.generation {
            return;
        }
        current.task = None;
        let (text, diagnostic) = match result {
            Ok((_, answer)) => {
                if current.history.len() >= 5 {
                    current.history.remove(0);
                }
                current
                    .history
                    .push((request.question.clone(), answer.clone()));
                (answer, None)
            }
            Err(error) => {
                let error = _redact_sensitive_text(&error);
                let message = Localization::new(settings.as_ref())
                    .t(
                        "poke.failed",
                        json!({"error":error.chars().take(120).collect::<String>()})
                            .as_object()
                            .unwrap(),
                    )
                    .unwrap_or_else(|_| error.clone());
                (message, Some(error))
            }
        };
        let _ = updates.send(ShellUpdate::Mascot(MascotUpdate::Revealed {
            request,
            text,
        }));
        drop(current);
        if let Some(error) = diagnostic {
            diagnostics.record(
                "error",
                "terminal.poke_failed",
                "Mascot request failed",
                json!({"error": error}).as_object().unwrap(),
            );
        }
    }));
    Ok(())
}

fn diagnose(
    context: &CommandContext,
    level: &str,
    name: &str,
    message: &str,
    values: serde_json::Value,
) {
    context
        .diagnostics
        .record(level, name, message, values.as_object().unwrap());
}

/// Discard delivery from the old chat without killing inspectable shell jobs.
pub async fn detach_previous_session_background(state: &SlashState) {
    state
        .background_resume_blocked
        .store(true, std::sync::atomic::Ordering::Relaxed);
    let context = state.run.context();
    stop_background_subagent_tasks(&context).await;
    state.background.discard_delivery();
    finish_working_round(Some(&context), true, Some("stopped"));
    state.active_preview.lock().take();
}

/// Only remove a plan region when this session actually had one. In particular,
/// do not put a projection update ahead of the history-selection request.
fn reset_transition_plan(state: &SlashState) {
    state
        .plan_expansion
        .store(false, std::sync::atomic::Ordering::Release);
    let had_plan = state
        .run
        .context()
        .lock()
        .plan()
        .is_some_and(|p| !p.steps.is_empty() && !p.is_complete());
    if !had_plan {
        return;
    }
    let presenter = state
        .active_preview
        .lock()
        .take()
        .and_then(|owner| owner.upgrade());
    if let Some(presenter) = presenter {
        presenter.reset_plan();
    } else {
        let _ = state.updates.send(ShellUpdate::ProjectedLines(Vec::new()));
    }
}

pub async fn apply_slash_result(
    result: SlashResult,
    context: &CommandContext,
    state: &SlashState,
) -> Result<(), String> {
    apply_slash_result_with_history(result, context, state, None).await
}

pub async fn apply_slash_result_with_history(
    result: SlashResult,
    context: &CommandContext,
    state: &SlashState,
    fixed_history: Option<super::history_display::HistoryStart>,
) -> Result<(), String> {
    apply_slash_result_scoped(result, context, state, fixed_history, None).await
}
pub async fn apply_slash_result_scoped(
    result: SlashResult,
    context: &CommandContext,
    state: &SlashState,
    fixed_history: Option<super::history_display::HistoryStart>,
    compression: Option<&super::maintenance_tasks::MaintenanceTasks>,
) -> Result<(), String> {
    let run = &state.run;
    let session = &context.session;
    if result.do_new {
        if !result.delete_current && !super::terminal_state::save_session(context, state) {
            return Ok(());
        }
        reset_transition_plan(state);
        state.poke_state.lock().reset();
        diagnose(
            context,
            "info",
            "terminal.new_chat_start",
            "New chat started",
            json!({}),
        );
        detach_previous_session_background(state).await;
        if result.delete_current {
            let id = session.lock().id.clone();
            context.sessions.delete(&id)?;
            if let Some(pinned) = &context.pinned {
                if pinned.get_pinned().iter().any(|entry| entry == &id) {
                    pinned.toggle(&id)?;
                }
            }
        }
        if let Some(skills) = &context.skills {
            skills.reset();
        }
        state.permissions.reset_session()?;
        context
            .sessions
            .new_chat(run.as_ref(), &run.working_directory().to_string_lossy())
            .await?;
        let _ = state.updates.send(ShellUpdate::Clear);
        let _ = state.updates.send(ShellUpdate::NewSessionWelcome);
        diagnose(
            context,
            "info",
            "terminal.new_chat_complete",
            "New chat ready",
            json!({}),
        );
    }
    if result.do_new {
        notify_session_changed(state);
    }
    if result.do_branch {
        if !super::terminal_state::save_session(context, state) {
            return Ok(());
        }
        reset_transition_plan(state);
        detach_previous_session_background(state).await;
        let new = {
            let session = session.lock();
            diagnose(
                context,
                "info",
                "terminal.branch_start",
                "Branching session",
                json!({"session_id":session.id.chars().take(16).collect::<String>(),"messages":session.messages.len()}),
            );
            context.sessions.prepare_branch(&session)?
        };
        context.sessions.activate(run.as_ref(), new.clone()).await?;
        diagnose(
            context,
            "info",
            "terminal.branch_complete",
            "Session branched",
            json!({"session_id":new.lock().id.chars().take(16).collect::<String>()}),
        );
    }
    if result.do_branch {
        notify_session_changed(state);
    }
    if let Some(id) = result.switch_session {
        let start = match fixed_history {
            Some(start) => start,
            None => {
                super::history_display::choose_history_start_in_shell(
                    &context.sessions.session_service,
                    &id,
                    context.settings.as_ref(),
                    context.ui.as_ref(),
                )
                .await?
            }
        };
        let short = id.chars().take(16).collect::<String>();
        diagnose(
            context,
            "info",
            "terminal.switch_session_start",
            "Switching terminal session",
            json!({"session_id":short}),
        );
        if !super::terminal_state::save_session(context, state) {
            return Ok(());
        }
        reset_transition_plan(state);
        detach_previous_session_background(state).await;
        let restored = context.sessions.switch_session(run.as_ref(), &id).await?;
        use crate::interfaces::cli::ui::agent::replay::{
            print_owned_session_history, session_history_store,
        };
        let (store, directory) = {
            let session = restored.clone();
            let sessions = context.sessions.clone();
            tokio::task::spawn_blocking(move || {
                let session = session.lock();
                let directory = sessions
                    .location(&session, false)
                    .ok()
                    .map(|path| path.join("clipboard_images"));
                session_history_store(&session, start).map(|store| (store, directory))
            })
            .await
            .map_err(|error| error.to_string())??
        };
        if state.poke_state.lock().reset() {
            let _ = state.updates.send(ShellUpdate::MascotClear);
        }
        crate::interfaces::cli::ui::configuration::legacy_read::with_ui_settings(
            context.settings.clone(),
            print_owned_session_history(&store, directory.as_deref(), &state.updates),
        )
        .await;
        let presenter = super::agent_presentation::TerminalPresentation::new(
            restored,
            run.context(),
            context.settings.clone(),
            state.updates.clone(),
            context.diagnostics.clone(),
        );
        presenter.bind_processes(&state.processes);
        presenter.bind_expanded_preview(state.expanded_preview.clone());
        presenter.bind_plan_expansion(state.plan_expansion.clone());
        presenter.refresh_preview();
        diagnose(
            context,
            "info",
            "terminal.switch_session_complete",
            "Terminal session switched",
            json!({"session_id":short}),
        );
    }
    if let Some(now) = state.run.session() {
        if !Arc::ptr_eq(&now, &context.session) {
            notify_session_changed(state);
        }
    }
    if let Some(provider_id) = result.switch_api {
        let model_id = result.switch_api_model.unwrap_or_default();
        let display = context
            .providers
            .get_provider(&provider_id)
            .and_then(|p| p.models.into_iter().find(|m| m.model_id == model_id))
            .map(|m| m.display_name)
            .unwrap_or_else(|| model_id.clone());
        context
            .runtime
            .activate_model(&provider_id, &model_id, &display)
            .await?;
        context.settings.set_values(
            json!({"active_api":provider_id,"active_api_model":model_id})
                .as_object()
                .unwrap()
                .clone(),
        )?;
    }
    if result.do_compress {
        handle_manual_compress(state, context, compression).await?;
    }
    if result.do_reflect {
        handle_reflect(state, context, None).await?;
    }
    if let Some(prompt) = result
        .skill_prompt
        .and_then(super::command_dispatch::enqueue_skill_prompt)
    {
        let continuation = context.session.lock().message_count() > 0;
        execute_text_with_presentation(
            state,
            context.settings.as_ref(),
            prompt,
            continuation,
            vec![],
            None,
        )
        .await?;
    }
    if let Some(question) = result.poke_question {
        start_poke(question, context, state)?;
    }
    Ok(())
}

pub type ReflectRunFactory = Arc<
    dyn Fn(
            &dyn FrontendAgentRun,
            crate::application::sessions::service::SharedSession,
        ) -> Result<Option<Arc<dyn FrontendAgentRun>>, String>
        + Send
        + Sync,
>;

/// Generate a summary explicitly, then apply it only after a usable result.
pub async fn handle_manual_compress(
    state: &SlashState,
    context: &CommandContext,
    compression: Option<&super::maintenance_tasks::MaintenanceTasks>,
) -> Result<Option<String>, String> {
    let session = &context.session;
    let history = context.sessions.recap(&mut session.lock())?;
    if history.trim().is_empty() {
        return Ok(None);
    }
    diagnose(
        context,
        "info",
        "terminal.compress_start",
        "Manual compression started",
        json!({"session_id":session.lock().id.chars().take(16).collect::<String>()}),
    );
    for attempt in 1..=3 {
        let _busy = super::activity_display::busy(
            context.ui.as_ref(),
            format!("{} ({attempt}/3)", context.tr("sh.compressing")),
        );
        let generation = state.maintenance.generate_compression(&history, "compress");
        let outcome = if let Some(owner) = compression {
            owner.run_manual_compression(generation).await
        } else {
            Some(generation.await)
        };
        let Some(outcome) = outcome else {
            return Ok(None);
        };
        let failure = match outcome {
            Ok((summary, model)) if !summary.trim().is_empty() => {
                let committed = context
                    .sessions
                    .compress(
                        state.run.clone(),
                        session.clone(),
                        summary.trim(),
                        &model,
                        None,
                        vec![],
                    )
                    .await;
                let session = match committed {
                    Ok(session) => session,
                    Err(error) => {
                        diagnose(
                            context,
                            "warning",
                            "terminal.compress_persist_failed",
                            "Compression was not saved; history retained",
                            json!({"error":error}),
                        );
                        context.ui.notice(error);
                        return Ok(None);
                    }
                };
                let summary = session
                    .lock()
                    .latest_compression()
                    .ok_or("Missing compression record")?
                    .summary
                    .clone();
                let presentation = state
                    .active_preview
                    .lock()
                    .as_ref()
                    .and_then(std::sync::Weak::upgrade);
                if let Some(presentation) = presentation {
                    presentation
                        .show_compression_marker(&session, &summary)
                        .await;
                } else {
                    let (settings, rendered) = (context.settings.clone(), summary.clone());
                    let timestamp = session.lock().updated_at;
                    let width = super::super::ui::terminal::term_size().0.max(1) as usize;
                    if let Ok(lines) = tokio::task::spawn_blocking(move || {
                        super::super::ui::configuration::legacy_read::use_ui_settings(
                            settings,
                            || {
                                super::super::ui::agent::replay::compression_marker(
                                    &rendered, timestamp, width,
                                )
                            },
                        )
                    })
                    .await
                    {
                        let _ = state.updates.send(ShellUpdate::StaticLines(lines));
                    }
                }
                diagnose(
                    context,
                    "info",
                    "terminal.compress_complete",
                    "Manual compression completed",
                    json!({"session_id":session.lock().id.chars().take(16).collect::<String>()}),
                );
                return Ok(Some(summary));
            }
            Ok(_) => context.tr("sh.compress_empty"),
            Err(error) => error,
        };
        diagnose(
            context,
            "warning",
            "terminal.compress_failed",
            "Manual compression attempt failed",
            json!({"attempt":attempt,"error":failure}),
        );
        context.ui.notice(format!("({attempt}/3) {failure}"));
    }
    Ok(None)
}

pub struct ReflectBindings {
    pub make_helper: ReflectRunFactory,
    pub interrupt: Arc<super::helpers::InterruptController>,
}

/// Use the configured reflection route without replacing the interactive run.
pub async fn handle_reflect(
    state: &SlashState,
    context: &CommandContext,
    bindings: Option<&ReflectBindings>,
) -> Result<(), String> {
    use crate::{
        application::{
            frontend::contracts::api_session, history_mapper::restore_api_session_history,
        },
        core::ports::{
            events::{CompositeEventSink, EventSink},
            interaction::FileDeliveryPort,
        },
    };
    let event = format_runtime_event("reflect_task", REFLECT_PROMPT)?;
    context
        .session
        .lock()
        .add_runtime_event(&event, &context.model)?;
    if state
        .updates
        .send(ShellUpdate::Append(REFLECT_PROMPT.into()))
        .is_err()
    {
        context.ui.print_static(REFLECT_PROMPT.into());
    }
    let helper = if let Some(bindings) = bindings {
        (bindings.make_helper)(state.run.as_ref(), context.session.clone())?
    } else {
        None
    };
    let run = helper.as_ref().unwrap_or(&state.run);
    let presentation = Arc::new(super::agent_presentation::TerminalPresentation::new(
        context.session.clone(),
        run.context(),
        context.settings.clone(),
        state.updates.clone(),
        context.diagnostics.clone(),
    ));
    presentation.bind_processes(&state.processes);
    presentation.bind_expanded_preview(state.expanded_preview.clone());
    presentation.bind_plan_expansion(state.plan_expansion.clone());
    *state.active_preview.lock() = Some(Arc::downgrade(&presentation));
    let telegram = super::command_dispatch::current_telegram().map(|(frontend, _)| frontend);
    let mut sinks = vec![presentation.clone() as Arc<dyn EventSink>];
    if let Some(telegram) = telegram
        .as_ref()
        .filter(|telegram| telegram.bridge.is_running())
    {
        sinks.push(telegram.presenter.clone());
    }
    let work = async {
        let response = run
            .execute(AgentRunRequest {
                request: UserRequest {
                    text: event,
                    images: vec![],
                },
                is_continuation: true,
                response_format_hint: super::agent_presentation::response_format_hint(
                    context.settings.as_ref(),
                ),
                event_sink: Some(Arc::new(CompositeEventSink::new(sinks))),
                file_delivery: telegram
                    .map(|telegram| Arc::new(telegram.bridge.clone()) as Arc<dyn FileDeliveryPort>),
                ..Default::default()
            })
            .await
            .map_err(|error| error.to_string())?;
        if !response.text.is_empty() && !presentation.has_printed_response() {
            let _ = state.updates.send(ShellUpdate::Reply(response.text));
        }
        Ok(())
    };
    let result = if let Some(bindings) = bindings {
        super::helpers::run_with_interrupt(
            work,
            context.session.clone(),
            Some(run.context()),
            context.sessions.clone(),
            bindings.interrupt.as_ref(),
            None,
        )
        .await
        .map(|_| ())
    } else {
        work.await
    };
    state.active_preview.lock().take();
    presentation.clear_live();
    if let Some(helper) = helper {
        let close = helper.close().await;
        let restored = api_session(state.run.conversation().as_ref()).and_then(|api| {
            restore_api_session_history(&context.session.lock(), &mut api.lock()).map(|_| ())
        });
        result.and(close).and(restored)
    } else {
        result
    }
}

pub async fn run_reflect_for_terminal(
    state: &SlashState,
    context: &CommandContext,
    bindings: &ReflectBindings,
) {
    if let Err(error) = handle_reflect(state, context, Some(bindings)).await {
        diagnose(
            context,
            "error",
            "terminal.reflect_failed",
            "Reflection failed",
            json!({"error":error}),
        );
        if state
            .updates
            .send(ShellUpdate::Notice(error.clone()))
            .is_err()
        {
            context.ui.notice(error);
        }
    }
}

pub(crate) fn notify_session_changed(state: &SlashState) {
    if let Some(session) = state.run.session() {
        let id = session.lock().id.clone();
        let dir = crate::infrastructure::configuration::paths::SESSIONS_DIR
            .join(id)
            .join("clipboard_images");
        let _ = state.updates.send(ShellUpdate::SessionChanged(dir));
    }
}

pub(super) async fn execute_text_with_presentation(
    state: &SlashState,
    settings: &dyn SettingsPort,
    text: String,
    continuation: bool,
    images: Vec<std::path::PathBuf>,
    presentation: Option<Arc<super::agent_presentation::TerminalPresentation>>,
) -> Result<(), String> {
    let stream = Arc::new(parking_lot::Mutex::new(String::new()));
    let callback = {
        let updates = state.updates.clone();
        Arc::new(move |chunk: &str| {
            let mut text = stream.lock();
            text.push_str(chunk);
            let _ = updates.send(ShellUpdate::Stream(text.clone()));
        })
    };
    use crate::core::ports::events::{CompositeEventSink, EventSink};
    let frontend = super::command_dispatch::current_telegram().map(|(frontend, _)| frontend);
    let mut sinks = Vec::<Arc<dyn EventSink>>::new();
    if let Some(presenter) = presentation.as_ref() {
        sinks.push(presenter.clone())
    }
    let mut runtime_events = Vec::new();
    let mut background_notifications = None;
    if let Some(frontend) = frontend.as_ref().filter(|f| f.bridge.is_running()) {
        sinks.push(frontend.presenter.clone());
    }
    if presentation.is_some() {
        let context = state.run.context();
        let mut ctx = context.lock();
        if !ctx.has_running_subagents() && state.background.has_pending_finished() {
            let (notice, notifications) =
                crate::application::agent::lifecycle_operations::partition_background_results(
                    state.background.drain(),
                    &mut ctx,
                )?;
            if !notice.is_empty() {
                runtime_events.push(notice);
            }
            background_notifications = Some(notifications);
            state
                .background_resume_blocked
                .store(false, std::sync::atomic::Ordering::Relaxed);
        }
    }
    let result = state
        .run
        .execute(AgentRunRequest {
            request: UserRequest { text, images },
            response_format_hint: super::agent_presentation::response_format_hint(settings),
            is_continuation: continuation,
            runtime_events,
            background_notifications,
            on_chunk: presentation.is_none().then_some(callback),
            event_sink: (!sinks.is_empty())
                .then(|| Arc::new(CompositeEventSink::new(sinks)) as Arc<dyn EventSink>),
            file_delivery: frontend.map(|f| {
                Arc::new(f.bridge.clone())
                    as Arc<dyn crate::core::ports::interaction::FileDeliveryPort>
            }),
            ..Default::default()
        })
        .await;
    if let Some(presenter) = &presentation {
        if result.is_err() || !state.run.context().lock().waiting_for_background {
            presenter.clear_live();
        }
    }
    let _ = state.updates.send(ShellUpdate::Stream(String::new()));
    match result {
        Ok(turn) => {
            if !turn.text.is_empty()
                && !presentation
                    .as_ref()
                    .is_some_and(|presenter| presenter.has_printed_response())
            {
                let _ = state.updates.send(ShellUpdate::Reply(turn.text));
            }
            Ok(())
        }
        Err(error) => Err(error.to_string()),
    }
}
