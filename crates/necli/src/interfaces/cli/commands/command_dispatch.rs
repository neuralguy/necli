//! Serialize terminal and Telegram actions through the invocation's slash callback.
use super::{
    definitions::contracts::{CommandContext, SlashResult},
    event_queue::TELEGRAM_ACTION_PREFIX,
    slash_handler::{apply_slash_result, SlashState},
};
use crate::{
    bootstrap::telegram_frontend::TelegramFrontend, interfaces::shared::agent_queue::RunSlash,
};
use serde_json::json;
use std::sync::Arc;

tokio::task_local! {
    static CURRENT: (Arc<TelegramFrontend>,bool);
}
tokio::task_local! {
    static TERMINAL_QUEUE: crate::interfaces::shared::agent_queue::AgentQueue;
    static LOCAL_VIEW_ONLY: bool;
}

pub(crate) async fn with_local_view<T>(
    view_only: bool,
    work: impl std::future::Future<Output = T>,
) -> T {
    LOCAL_VIEW_ONLY.scope(view_only, work).await
}

/// A terminal-only invocation with no authority to alter the active turn.
pub(crate) fn local_view_only() -> bool {
    LOCAL_VIEW_ONLY
        .try_with(|view_only| *view_only)
        .unwrap_or(false)
}

pub async fn with_agent_queue<T>(
    queue: crate::interfaces::shared::agent_queue::AgentQueue,
    work: impl std::future::Future<Output = T>,
) -> T {
    TERMINAL_QUEUE.scope(queue, work).await
}

/// Return the prompt only when no terminal queue is bound to this task.
pub fn enqueue_skill_prompt(prompt: String) -> Option<String> {
    match TERMINAL_QUEUE.try_with(Clone::clone) {
        Ok(queue) => {
            queue.submit_user(prompt);
            None
        }
        Err(_) => Some(prompt),
    }
}

pub fn current_telegram() -> Option<(Arc<TelegramFrontend>, bool)> {
    CURRENT.try_with(Clone::clone).ok()
}
pub async fn with_telegram<T>(
    frontend: Option<Arc<TelegramFrontend>>,
    remote: bool,
    request: impl std::future::Future<Output = T>,
) -> T {
    match frontend {
        Some(frontend) => CURRENT.scope((frontend, remote), request).await,
        None => request.await,
    }
}
pub async fn _run_slash(
    text: String,
    frontend: Option<Arc<TelegramFrontend>>,
    run: RunSlash,
) -> Result<(), String> {
    let remote = text.starts_with(TELEGRAM_ACTION_PREFIX);
    with_telegram(frontend, remote, run(text)).await
}
pub async fn _apply_tg_action(
    state: &SlashState,
    context: &CommandContext,
    action: &str,
) -> Result<(), String> {
    let (name, mut placeholder) = action.split_once(':').unwrap_or((action, ""));
    if !matches!(
        name,
        "stop_background" | "new_chat" | "switch_session" | "compress"
    ) {
        context.diagnostics.record(
            "warning",
            "terminal.telegram_unknown_action",
            "Unknown Telegram action",
            json!({"action":name}).as_object().unwrap(),
        );
        return Ok(());
    }
    let Some((frontend, _)) = current_telegram() else {
        return Err("Telegram integration is not composed for this terminal run".into());
    };
    let bridge = &frontend.bridge;
    let result: Result<(), String> = async {
        match name {
            "stop_background" => {
                state
                    .background_resume_blocked
                    .store(true, std::sync::atomic::Ordering::Relaxed);
                context.runtime.stop_background_wait().await;
                if bridge.is_running() {
                    bridge.end_turn(false).await
                }
            }
            "new_chat" => {
                apply_slash_result(
                    SlashResult {
                        do_new: true,
                        ..Default::default()
                    },
                    context,
                    state,
                )
                .await?;
                if bridge.is_running() {
                    bridge.send(format!("<b>{}</b>", bridge.t("tgm.new_chat_done")), false)
                }
            }
            "switch_session" => {
                if context.session.lock().id != placeholder {
                    super::slash_handler::apply_slash_result_with_history(
                        SlashResult {
                            switch_session: Some(placeholder.into()),
                            ..Default::default()
                        },
                        context,
                        state,
                        Some(super::history_display::HistoryStart::Tail),
                    )
                    .await?;
                }
                if bridge.is_running() {
                    bridge.send_session_history(&state.run.session().ok_or("No active session")?)?
                }
            }
            "compress" => {
                if let Some(topics) = bridge.topics() {
                    let (thread, rest) =
                        placeholder.split_once(':').ok_or("Invalid topic action")?;
                    placeholder = rest;
                    let session_id = context.session.lock().id.clone();
                    if topics.find(&session_id)?
                        != Some(thread.parse().map_err(|_| "Invalid topic")?)
                    {
                        bridge
                            .replace_message_text(
                                placeholder.parse().map_err(|_| "Invalid placeholder")?,
                                &bridge.t("tgm.topic_inactive"),
                            )
                            .await;
                        return Ok(());
                    }
                }
                let previous = context
                    .session
                    .lock()
                    .latest_compression()
                    .map(|c| c.id.clone());
                apply_slash_result(
                    SlashResult {
                        do_compress: true,
                        ..Default::default()
                    },
                    context,
                    state,
                )
                .await?;
                if !bridge.is_running() {
                    return Ok(());
                }
                let session = state.run.session().ok_or("No active session")?;
                let text = session
                    .lock()
                    .latest_compression()
                    .filter(|c| Some(&c.id) != previous.as_ref() && !c.summary.is_empty())
                    .map(|c| html_escape::encode_text(&c.summary).into_owned())
                    .unwrap_or_else(|| format!("<i>{}</i>", bridge.t("tgm.compress_failed")));
                if placeholder.is_empty() {
                    bridge.send(text, false)
                } else {
                    bridge
                        .replace_message_text(
                            placeholder.parse().map_err(|_| "Invalid placeholder")?,
                            &text,
                        )
                        .await
                }
            }
            _ => unreachable!("checked action before dispatch"),
        }
        Ok(())
    }
    .await;
    if let Err(error) = result {
        bridge.record(
            "warning",
            "terminal.telegram_action_failed",
            "Telegram action failed",
            json!({"action":name,"error":error}),
        );
        if bridge.is_running() {
            if name == "switch_session" {
                bridge.send(bridge.t("tgm.session_switch_failed"), true)
            } else {
                bridge.send(
                    format!(
                        "❌ <i>tg action {}: {}</i>",
                        html_escape::encode_text(name),
                        html_escape::encode_text(&error)
                    ),
                    false,
                )
            }
        }
    }
    Ok(())
}

/// Report a slash command failure once; queue maintenance continues normally.
pub fn report_slash_failure(
    text: &str,
    error: &str,
    diagnostics: &dyn crate::core::ports::diagnostics::DiagnosticSink,
    ui: &dyn super::definitions::contracts::CommandUi,
) {
    let name = super::slash::split_command(text).map_or(text, |(name, _)| name);
    diagnostics.record(
        "error",
        "terminal.slash_failed",
        "Slash command failed",
        json!({"command":name,"error":error}).as_object().unwrap(),
    );
    ui.notice(format!("Command {name} failed: {error}"));
}

/// Toggle the active session's plan, including when there is no turn presenter.
pub fn toggle_terminal_plan(
    state: &SlashState,
    settings: Arc<dyn crate::core::ports::settings::SettingsPort>,
    ui: &dyn super::definitions::contracts::CommandUi,
) -> Result<(), String> {
    use crate::interfaces::{
        cli::ui::{
            agent::plan_view::render_plan_panel, configuration::legacy_read::use_ui_settings,
            shell::ShellUpdate,
        },
        shared::localization::Localization,
    };
    use std::sync::atomic::Ordering;
    let context = state.run.context();
    let plan = context.lock().plan();
    let key = match plan.as_ref().filter(|plan| !plan.steps.is_empty()) {
        None => "plan.none",
        Some(plan) if plan.is_complete() => "plan.completed",
        Some(plan) => {
            let presenter = state
                .active_preview
                .lock()
                .as_ref()
                .and_then(std::sync::Weak::upgrade);
            let expanded = !state.plan_expansion.fetch_xor(true, Ordering::AcqRel);
            if let Some(presenter) = presenter {
                presenter.refresh_preview();
            } else {
                let lines = use_ui_settings(settings.clone(), || {
                    render_plan_panel(
                        plan,
                        plan.current_step_index().map(|n| n as i64),
                        expanded,
                        !expanded,
                        "/plan",
                    )
                });
                let _ = state.updates.send(ShellUpdate::ProjectedLines(lines));
            }
            // Redrawing is the feedback for a successful toggle.
            return Ok(());
        }
    };
    ui.notice(Localization::new(settings.as_ref()).t(key, &Default::default())?);
    Ok(())
}
