use super::slash_handler::SlashState;
use crate::{
    application::agent::{
        lifecycle_operations::partition_background_results, requests::AgentRunRequest,
        working::finish_working_round,
    },
    core::ports::{background::BackgroundManager, settings::SettingsPort},
    interfaces::{cli::ui::shell::ShellUpdate, shared::agent_queue::AgentQueue},
};
use std::{sync::Arc, time::Duration};

pub const BACKGROUND_COMMAND: &str = "\0bg-resume";
pub const COMPRESSION_COMMAND: &str = "\0apply-compression";
pub const TELEGRAM_ACTION_PREFIX: &str = "\0tg-action:";

pub fn queue_background_resume(
    queue: &AgentQueue,
    state: &SlashState,
    background: &dyn BackgroundManager,
    settings: &dyn SettingsPort,
) {
    if state
        .background_resume_blocked
        .load(std::sync::atomic::Ordering::Relaxed)
    {
        return;
    }
    let ready = {
        let context = state.run.context();
        let ctx = context.lock();
        ctx.waiting_for_background && !ctx.hard_interrupted && !ctx.has_running_subagents()
    };
    if !ready {
        return;
    }
    if background.has_pending_finished() {
        if !settings
            .get("background_autoresume", true.into())
            .as_bool()
            .unwrap_or(true)
        {
            return;
        }
    } else if background.running() {
        return;
    }
    if !queue
        .pending()
        .iter()
        .any(|item| item.text == BACKGROUND_COMMAND)
    {
        queue.submit_slash(BACKGROUND_COMMAND, true, false);
    }
}

pub async fn background_pump(
    queue: AgentQueue,
    state: Arc<SlashState>,
    background: Arc<dyn BackgroundManager>,
    settings: Arc<dyn SettingsPort>,
) {
    loop {
        let Some(event) = background.get_finish_event() else {
            tokio::time::sleep(Duration::from_millis(500)).await;
            continue;
        };
        event.wait().await;
        background.clear_finish_event(true);
        queue_background_resume(&queue, &state, background.as_ref(), settings.as_ref());
    }
}

pub struct BackgroundResumeBindings {
    pub sessions: Arc<crate::application::frontend::session_service::FrontendSessionService>,
    pub settings: Arc<dyn SettingsPort>,
    pub diagnostics: Arc<dyn crate::core::ports::diagnostics::DiagnosticSink>,
    pub interrupt: Arc<super::helpers::InterruptController>,
}

pub async fn run_background_resume(
    state: &SlashState,
    background: &dyn BackgroundManager,
) -> Result<(), String> {
    run_background_resume_with(state, background, None)
        .await
        .map(|_| ())
}

/// Return true for a completed continuation, so the owner can run its
/// post-turn maintenance and mentor hooks just as it does after a user turn.
pub async fn run_background_resume_with(
    state: &SlashState,
    background: &dyn BackgroundManager,
    bindings: Option<&BackgroundResumeBindings>,
) -> Result<bool, String> {
    run_background_resume_with_route(state, background, bindings, None).await
}

pub async fn run_background_resume_with_route(
    state: &SlashState,
    background: &dyn BackgroundManager,
    bindings: Option<&BackgroundResumeBindings>,
    header: Option<&Arc<super::activity_display::RouteHeader>>,
) -> Result<bool, String> {
    use super::activity_display::{set_activity_status, turn_activity_outcome};
    use crate::core::ports::events::{CompositeEventSink, EventSink};
    let context = state.run.context();
    if state
        .background_resume_blocked
        .load(std::sync::atomic::Ordering::Relaxed)
        || {
            let ctx = context.lock();
            ctx.hard_interrupted || !ctx.waiting_for_background || ctx.has_running_subagents()
        }
    {
        return Ok(false);
    }
    background.clear_finish_event(false);
    let results = background.drain();
    let (notice, notifications) = partition_background_results(results, &mut context.lock())?;
    let runtime_events = if notice.is_empty() {
        vec![]
    } else {
        vec![notice]
    };
    let telegram = super::command_dispatch::current_telegram()
        .map(|(f, _)| f)
        .filter(|f| f.bridge.is_running());
    if runtime_events.is_empty() && notifications.is_empty() {
        finish_working_round(Some(&context), false, None);
        if !context.lock().waiting_for_background {
            state.active_preview.lock().take();
            state
                .background_resume_blocked
                .store(true, std::sync::atomic::Ordering::Relaxed);
            if let Some(frontend) = &telegram {
                frontend.bridge.end_turn(false).await
            }
        }
        return Ok(false);
    }

    let session = state.run.session();
    let presentation = if let Some(bindings) = bindings {
        let session = session
            .as_ref()
            .ok_or("Terminal run has no active session")?;
        set_activity_status(
            state.run.as_ref(),
            "working",
            bindings.settings.as_ref(),
            bindings.diagnostics.as_ref(),
        );
        let presenter = Arc::new(super::agent_presentation::TerminalPresentation::new(
            session.clone(),
            context.clone(),
            bindings.settings.clone(),
            state.updates.clone(),
            bindings.diagnostics.clone(),
        ));
        presenter.bind_processes(&state.processes);
        if let Some(header) = header {
            presenter.bind_route_observer(header.begin(&state.run, session));
        }
        Some(presenter)
    } else {
        None
    };
    let mut sinks = Vec::<Arc<dyn EventSink>>::new();
    if let Some(frontend) = &telegram {
        frontend.bridge.begin_turn()?;
        sinks.push(frontend.presenter.clone());
    }
    if let Some(presentation) = &presentation {
        let previous = state
            .active_preview
            .lock()
            .take()
            .and_then(|owner| owner.upgrade());
        if let Some(previous) = previous {
            presentation.inherit_waiting_round(&previous);
        }
        presentation.bind_expanded_preview(state.expanded_preview.clone());
        presentation.bind_plan_expansion(state.plan_expansion.clone());
        sinks.insert(0, presentation.clone());
        *state.active_preview.lock() = Some(Arc::downgrade(presentation));
    }
    let work = async {
        let execute = state.run.execute(AgentRunRequest {
            is_continuation: true,
            background_resume: true,
            response_format_hint: bindings.and_then(|bindings| {
                super::agent_presentation::response_format_hint(bindings.settings.as_ref())
            }),
            user_initiated: false,
            background_notifications: Some(notifications),
            runtime_events,
            event_sink: (!sinks.is_empty())
                .then(|| Arc::new(CompositeEventSink::new(sinks)) as Arc<dyn EventSink>),
            file_delivery: telegram.as_ref().map(|frontend| {
                Arc::new(frontend.bridge.clone())
                    as Arc<dyn crate::core::ports::interaction::FileDeliveryPort>
            }),
            ..Default::default()
        });
        let result = if let Some(presentation) = &presentation {
            presentation.repaint_while(execute).await
        } else {
            execute.await
        };
        result.map_err(|error| error.to_string())
    };
    let (result, cancelled) = if let Some(bindings) = bindings {
        let session = session.expect("validated for bound terminal presentation");
        match super::helpers::run_with_interrupt(
            work,
            session,
            Some(context.clone()),
            bindings.sessions.clone(),
            bindings.interrupt.as_ref(),
            None,
        )
        .await
        {
            Ok((result, _, cancelled)) => (Ok(result), cancelled),
            Err(error) => (Err(error), false),
        }
    } else {
        (work.await.map(Some), false)
    };
    let waiting = !cancelled && result.is_ok() && context.lock().waiting_for_background;
    if let Some(presentation) = &presentation {
        if !waiting {
            state.active_preview.lock().take();
            presentation.clear_live();
        }
    }
    state
        .background_resume_blocked
        .store(!waiting, std::sync::atomic::Ordering::Relaxed);
    if let Some(frontend) = &telegram {
        if let Err(error) = &result {
            frontend.bridge.report_turn_failure(error)
        }
        frontend.bridge.end_turn(waiting).await;
    }
    if let Some(bindings) = bindings {
        let status = turn_activity_outcome(waiting, cancelled || result.is_err());
        set_activity_status(
            state.run.as_ref(),
            status,
            bindings.settings.as_ref(),
            bindings.diagnostics.as_ref(),
        );
        if let Err(error) = &result {
            bindings.diagnostics.record(
                "error",
                "terminal.resume_failed",
                "Background-resume turn failed",
                serde_json::json!({"error":error}).as_object().unwrap(),
            );
            let _ = state.updates.send(ShellUpdate::AgentError(error.clone()));
            return Ok(false);
        }
    }
    if waiting {
        if let Some(event) = background.get_finish_event() {
            event.set();
        }
    }
    if let Some(result) = result? {
        if !cancelled
            && !result.text.is_empty()
            && !presentation
                .as_ref()
                .is_some_and(|p| p.has_printed_response())
        {
            let _ = state.updates.send(ShellUpdate::Reply(result.text));
        }
    }
    Ok(!cancelled)
}

/// Pump incoming Telegram messages onto the same worker as terminal submissions.
/// Reacquire the queue after disconnects; a bot switch creates a fresh transport.
pub async fn _tg_pump(
    queue: AgentQueue,
    bridge: crate::interfaces::telegram::bridge::TelegramBridge,
    refresh_appearance: super::terminal_input::RefreshAppearance,
) {
    tg_pump_with_terminal_submissions(queue, bridge, refresh_appearance, None).await
}

pub async fn tg_pump_with_terminal_submissions(
    queue: AgentQueue,
    bridge: crate::interfaces::telegram::bridge::TelegramBridge,
    refresh_appearance: super::terminal_input::RefreshAppearance,
    terminal: Option<
        tokio::sync::mpsc::UnboundedSender<crate::interfaces::cli::ui::shell::Submission>,
    >,
) {
    let poll = Duration::from_secs(1);
    loop {
        let Some(incoming) = bridge.incoming_queue().filter(|_| bridge.is_running()) else {
            tokio::time::sleep(poll).await;
            continue;
        };
        let Ok(Some(message)) = tokio::time::timeout(poll, incoming.get()).await else {
            continue;
        };
        let text = message.text.trim();
        if text.is_empty() && message.attachments.is_empty() {
            continue;
        }
        if text.starts_with('/') && message.attachments.is_empty() {
            if let Some(terminal) = &terminal {
                // Immediacy, transcript refresh and /exit belong to the same
                // terminal router used by local commands, not the model queue.
                if terminal
                    .send((
                        crate::interfaces::cli::ui::submissions::SUBMIT_TG,
                        text.into(),
                    ))
                    .is_err()
                {
                    return;
                }
                continue;
            }
        }
        if let Err(error) = refresh_appearance() {
            bridge.report_queue_failure(&error);
            continue;
        }
        if let Some(action) = text
            .strip_prefix("__tg_action__:")
            .filter(|_| message.message_id.is_none())
        {
            queue.submit_slash(
                format!("{TELEGRAM_ACTION_PREFIX}{action}"),
                matches!(action, "stop_background" | "new_chat"),
                false,
            );
            continue;
        }
        let resume_wait = match bridge.in_active_topic(message.message_id) {
            Ok(active) => active,
            Err(error) => {
                bridge.report_queue_failure(&error);
                continue;
            }
        };
        queue.submit_telegram(text, message.message_id, message.attachments, resume_wait);
        if let Some(id) = message.message_id {
            bridge.schedule_queue_notice(id).await
        }
    }
}
