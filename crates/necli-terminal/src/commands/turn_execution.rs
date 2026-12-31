use super::{
    agent_presentation::TerminalPresentation,
    helpers::print_response_separator,
    slash_handler::{execute_text_with_presentation, SlashState},
};
use crate::{
    application::{
        attachment_context::append_attachment_context,
        frontend::session_service::FrontendSessionService,
    },
    core::{
        models::{agent_events::RoundProgressEvent, telegram::IncomingAttachment},
        ports::{diagnostics::DiagnosticSink, events::EventSink},
    },
    infrastructure::persistence::settings_store::FileStamp,
    interfaces::{
        cli::ui::{file_context::expand_at_references, shell::ShellUpdate},
        shared::{
            agent_queue::claimed_clipboard_markers,
            clipboard_images::{owned_image, ClipboardIdentity, HISTORY_MARKER},
            localization::Localization,
        },
    },
};
use serde_json::{json, Value};
use std::sync::Arc;

/// Keep the terminal interaction and permission ports installed everywhere
/// except during a Telegram-originated request, including on cancellation.
struct TelegramInteractions {
    run: Arc<crate::application::agent::runner::AgentRun>,
    poll: Option<Arc<dyn crate::core::ports::interaction::UserInteractionPort>>,
    permissions: Option<Arc<dyn crate::core::ports::permission::PermissionPolicy>>,
}
impl TelegramInteractions {
    fn install(frontend: &necli_telegram_bridge::frontend::TelegramFrontend) -> Option<Self> {
        let run = frontend.host_run.get()?.upgrade()?;
        let (interaction, policy) = frontend.interactions();
        let poll = run.interaction_port.write().replace(interaction);
        let permissions = run.context.lock().permission_policy.replace(policy);
        Some(Self {
            run,
            poll,
            permissions,
        })
    }
}
impl Drop for TelegramInteractions {
    fn drop(&mut self) {
        *self.run.interaction_port.write() = self.poll.take();
        self.run.context.lock().permission_policy = self.permissions.take();
    }
}

/// Record the human's original text separately from file context sent to the model.
pub async fn execute_user_turn(
    state: &SlashState,
    sessions: &FrontendSessionService,
    parts: Vec<String>,
    files: Vec<IncomingAttachment>,
    diagnostics: Arc<dyn DiagnosticSink>,
    settings: Arc<dyn crate::core::ports::settings::SettingsPort>,
) -> Result<(), String> {
    execute_user_turn_with_status(
        state,
        sessions,
        parts,
        files,
        diagnostics,
        settings,
        TurnStatus {
            repaint: &|| {},
            header: None,
        },
    )
    .await
}

pub struct TurnStatus<'a> {
    pub repaint: &'a (dyn Fn() + Send + Sync),
    pub header: Option<&'a Arc<super::activity_display::RouteHeader>>,
}

/// The terminal refreshes the header after recording the submitted message,
/// before the first streamed tool or permission request may cover the input.
pub async fn execute_user_turn_with_status(
    state: &SlashState,
    sessions: &FrontendSessionService,
    parts: Vec<String>,
    mut files: Vec<IncomingAttachment>,
    diagnostics: Arc<dyn DiagnosticSink>,
    settings: Arc<dyn crate::core::ports::settings::SettingsPort>,
    status: TurnStatus<'_>,
) -> Result<(), String> {
    let telegram = super::command_dispatch::current_telegram();
    let remote = telegram.as_ref().is_some_and(|(_, remote)| *remote);
    let user = parts.join("\n");
    let preview = if user.is_empty() {
        files
            .iter()
            .map(|file| file.name.as_str())
            .collect::<Vec<_>>()
            .join(", ")
    } else {
        user.clone()
    };
    let topics = telegram
        .as_ref()
        .filter(|_| remote)
        .and_then(|(frontend, _)| frontend.bridge.topics());
    if let Some(topics) = &topics {
        let target = {
            let _guard = topics.lock.lock().await;
            topics.prepare(topics.thread(), &preview, false, false)?
        };
        let id = target.lock().id.clone();
        let previous = state
            .run
            .session()
            .ok_or("Terminal session is not available")?;
        if previous.lock().id != id {
            super::slash_handler::detach_previous_session_background(state).await;
            sessions.save(&mut previous.lock())?;
            sessions.activate(state.run.as_ref(), target).await?;
            state.poke_state.lock().reset();
            super::slash_handler::notify_session_changed(state);
            let _ = state.updates.send(ShellUpdate::Clear);
        }
    }
    let session = state
        .run
        .session()
        .ok_or("Terminal session is not available")?;
    let route_observer = status
        .header
        .map(|header| header.begin(&state.run, &session));
    let workdir = state.run.working_directory();
    let model = state.run.model();
    let model = if model.display_name.is_empty() {
        model.model_id
    } else {
        model.display_name
    };
    let first = session.lock().message_count() == 0;
    let mut clipboard_markers = if remote {
        Vec::new()
    } else {
        claimed_clipboard_markers()
    };
    let (message, references) = {
        let mut current = session.lock();
        if first && topics.is_none() && !preview.trim().is_empty() {
            let previous = if remote {
                None
            } else {
                Some(sessions.location(&current, false)?.join("clipboard_images"))
            };
            // Only a file witnessed in the old owned folder can follow this
            // rename. Arbitrary paths, including other chats, are not rebased.
            let witnessed = previous.as_deref().map(|directory| {
                files
                    .iter()
                    .filter(|file| file.is_image)
                    .filter_map(|file| {
                        let path = owned_image(directory, &file.path)?;
                        let stamp = FileStamp::read(&path).ok()?;
                        Some((file.path.clone(), stamp))
                    })
                    .collect::<Vec<_>>()
            });
            sessions.rename(&mut current, &preview)?;
            if let Some((previous, witnessed)) = previous.zip(witnessed) {
                let directory = sessions.location(&current, false)?.join("clipboard_images");
                if directory != previous {
                    let _ = state.updates.send(ShellUpdate::ClipboardDirectoryRenamed {
                        previous,
                        current: directory.clone(),
                    });
                    for (old, stamp) in witnessed {
                        let path =
                            directory.join(old.file_name().ok_or("Missing clipboard filename")?);
                        let checked = owned_image(&directory, &path)
                            .and_then(|path| FileStamp::read(&path).ok());
                        if checked != Some(stamp) {
                            return Err(
                                "The clipboard image changed while naming the session".into()
                            );
                        }
                        for file in files.iter_mut().filter(|file| file.path == old) {
                            file.path = path.clone();
                        }
                        for marker in clipboard_markers.iter_mut().filter(|mark| mark.path == old) {
                            marker.path = path.clone();
                        }
                    }
                }
            }
        }
        let clipboard_directory = if clipboard_markers.is_empty() {
            None
        } else {
            sessions
                .location(&current, false)
                .ok()
                .map(|path| path.join("clipboard_images"))
        };
        let references = files
            .iter()
            .map(|file| {
                let mut record = file.to_history();
                if file.is_image && !remote {
                    let suffix = file
                        .path
                        .extension()
                        .and_then(|e| e.to_str())
                        .unwrap_or("png");
                    record.insert(
                        "mime".into(),
                        format!("image/{}", if suffix == "jpg" { "jpeg" } else { suffix }).into(),
                    );
                    if let Some(dir) = clipboard_directory.as_deref() {
                        let mut matches = clipboard_markers
                            .iter()
                            .filter(|mark| mark.path == file.path && mark.marker.matches(&user));
                        if let Some(mark) = matches.next().filter(|_| matches.next().is_none()) {
                            if ClipboardIdentity::read(dir, &file.path).as_ref()
                                == Some(&mark.marker.identity)
                            {
                                if let Ok(value) = serde_json::to_value(&mark.marker) {
                                    record.insert(HISTORY_MARKER.into(), value);
                                }
                            }
                        }
                    }
                }
                Value::Object(record)
            })
            .collect::<Vec<_>>();
        let message = current.add_user_message(&user, &model, Some(references.clone()))?;
        (message, references)
    };
    if let Some(topics) = topics.filter(|_| first) {
        topics
            .name_first_turn(topics.thread(), &session, &preview)
            .await?
    }
    {
        use crate::interfaces::cli::ui::{
            prompt::InputPrompt, terminal::term_size, transcript_links::clipboard_links,
        };
        // Use the same submission instant for the initial echo and every
        // replay, even when token counting spans a clock boundary.
        let submitted = crate::interfaces::shared::time::format_local(message.timestamp, false)
            .unwrap_or_default();
        let time = submitted.rsplit(' ').next().unwrap_or_default();
        let width = usize::from(term_size().0);
        let mut echo = if user.is_empty() {
            vec![preview.clone()]
        } else {
            parts
        };
        if !user.is_empty() {
            if let Some(last) = echo.last_mut() {
                for (file, record) in files.iter().zip(&references) {
                    if record.get(HISTORY_MARKER).is_none() {
                        last.push_str(&format!("\n[{}]", file.name));
                    }
                }
            }
        }
        let links = if !remote && echo.len() == 1 && !clipboard_markers.is_empty() {
            sessions
                .location(&session.lock(), false)
                .ok()
                .map_or_else(Vec::new, |path| {
                    clipboard_links(&user, &references, &path.join("clipboard_images"))
                })
        } else {
            Vec::new()
        };
        for part in echo {
            let output = InputPrompt::echo_submitted_with_links(
                settings.as_ref(),
                &part,
                time,
                state.run.mode().as_str(),
                if remote { "📱 " } else { "" },
                width,
                &links,
            );
            if !output.text.is_empty() {
                let event = if output.has_links() {
                    ShellUpdate::LinkedEcho(output)
                } else {
                    ShellUpdate::Echo(output.text)
                };
                let _ = state.updates.send(event);
            }
        }
    }
    (status.repaint)();
    let original = user.clone();
    let log = diagnostics.clone();
    let (_, context, _) = tokio::task::spawn_blocking(move || {
        expand_at_references(&original, &workdir, log.as_ref())
    })
    .await
    .map_err(|e| e.to_string())?;
    let model_input = append_attachment_context(&user, &references)?;
    let model_input = if context.is_empty() {
        model_input
    } else {
        format!("{context}\n\n{model_input}")
    };
    let images = files
        .into_iter()
        .filter(|file| file.is_image)
        .map(|file| file.path)
        .collect();
    let context = state.run.context();
    let previous = state
        .active_preview
        .lock()
        .as_ref()
        .and_then(|p| p.upgrade());
    let presentation = previous
        .filter(|p| p.resume_workers(&session, &context))
        .unwrap_or_else(|| {
            let presentation = Arc::new(TerminalPresentation::new(
                session.clone(),
                context,
                settings.clone(),
                state.updates.clone(),
                diagnostics.clone(),
            ));
            presentation.bind_processes(&state.processes);
            presentation
        });
    presentation.bind_expanded_preview(state.expanded_preview.clone());
    presentation.bind_plan_expansion(state.plan_expansion.clone());
    presentation.bind_mascot(state.mascot_hooks.clone());
    if let Some(observer) = route_observer {
        presentation.bind_route_observer(observer);
    }
    *state.active_preview.lock() = Some(Arc::downgrade(&presentation));
    if let Some(hooks) = &state.mascot_hooks {
        hooks.lock().turn_started();
    }
    let active = telegram
        .as_ref()
        .filter(|(frontend, _)| frontend.bridge.is_running());
    let _interactions = telegram
        .as_ref()
        .filter(|_| remote)
        .and_then(|(frontend, _)| TelegramInteractions::install(frontend));
    let repaint = presentation.clone();
    let execute_turn = async {
        if let Some((frontend, _)) = active {
            let bridge = &frontend.bridge;
            if remote {
                bridge.begin_turn()?
            } else {
                bridge.begin_terminal_turn(&session, &preview).await?
            }
            bridge
                .begin_user_task(&preview, session.clone(), &message.id, state.run.model())
                .await?;
        }
        let model = state.run.model();
        if model.provider_id.is_empty() || model.model_id.is_empty() {
            let error =
                Localization::new(settings.as_ref()).t("status.no_model", &Default::default())?;
            presentation.emit(
                &RoundProgressEvent {
                    kind: "finish".into(),
                    outcome: Some("failed".into()),
                    error: error.clone(),
                    ..Default::default()
                }
                .into(),
            );
            return Err(error);
        }
        execute_text_with_presentation(
            state,
            settings.as_ref(),
            model_input,
            !first,
            images,
            Some(presentation),
        )
        .await
    };
    let result = repaint.repaint_while(execute_turn).await;
    let waiting = result.is_ok() && state.run.context().lock().waiting_for_background;
    if !waiting {
        state.active_preview.lock().take();
    }
    if let Some(hooks) = state
        .mascot_hooks
        .as_ref()
        .filter(|_| result.is_ok() && !waiting)
    {
        let cancelled = state.run.context().lock().interrupted;
        hooks.lock().turn_done(cancelled);
    }
    if let Some((frontend, _)) = active {
        if let Err(error) = &result {
            frontend.bridge.report_turn_failure(error)
        }
        frontend.bridge.end_turn(waiting).await;
    }
    print_response_separator(&state.updates);
    let saved = sessions.save(&mut session.lock());
    if let Err(error) = &saved {
        diagnostics.record(
            "warning",
            "terminal.session_save_failed",
            "Terminal session could not be saved",
            json!({"error":error}).as_object().unwrap(),
        );
    }
    result.and(saved)
}
