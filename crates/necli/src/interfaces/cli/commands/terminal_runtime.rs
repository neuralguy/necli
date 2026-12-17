use super::{
    event_queue::{background_pump, BACKGROUND_COMMAND},
    maintenance_tasks::{MaintenanceTasks, COMPRESSION_COMMAND},
    shell_command::run_shell_command,
    terminal_input::{
        local_view_for, route_terminal_submission, Input, LocalView, RefreshAppearance,
    },
    terminal_state::InteractiveState,
};
use crate::{
    core::models::telegram::IncomingAttachment,
    interfaces::{
        cli::ui::{
            agent::{render_store::RenderStore, replay::print_owned_session_history},
            configuration::legacy_read::with_ui_settings,
            shell::{Shell, ShellUpdate, Submission},
        },
        shared::{
            agent_queue::{AgentQueue, QueueHooks, RunSlash, RunTurn, WeakAgentQueue},
            localization::Localization,
        },
    },
};
use std::sync::Arc;
use tokio::{sync::mpsc, task::JoinSet};

pub struct TerminalCallbacks {
    pub refresh_appearance: RefreshAppearance,
    pub run_turn: RunTurn,
    pub run_slash: RunSlash,
    pub maintenance: MaintenanceTasks,
    pub telegram: Option<Arc<crate::bootstrap::telegram_frontend::TelegramFrontend>>,
}

pub async fn run_terminal(
    shell: Shell,
    submissions: mpsc::UnboundedReceiver<Submission>,
    display_updates: mpsc::UnboundedReceiver<ShellUpdate>,
    state: Arc<InteractiveState>,
    callbacks: TerminalCallbacks,
) -> Result<(), String> {
    run_terminal_with_startup(shell, submissions, display_updates, state, callbacks, None).await
}

type TerminalStartup = (
    Arc<crate::bootstrap::lifecycle::ApplicationLifecycle>,
    tokio::sync::watch::Sender<bool>,
    Option<(RenderStore, Option<std::path::PathBuf>)>,
);

pub(crate) async fn run_terminal_with_startup(
    mut shell: Shell,
    mut submissions: mpsc::UnboundedReceiver<Submission>,
    mut display_updates: mpsc::UnboundedReceiver<ShellUpdate>,
    state: Arc<InteractiveState>,
    callbacks: TerminalCallbacks,
    mut startup: Option<TerminalStartup>,
) -> Result<(), String> {
    let terminal_started = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64();
    let updates = state.slash_state.updates.clone();
    let terminal_commands = shell.submissions.clone();
    let waiting = state.slash_state.run.clone();
    let telegram = callbacks.telegram.clone();
    let remote_turn = |remote: bool| -> RunTurn {
        let frontend = telegram.clone();
        let run = callbacks.run_turn.clone();
        Arc::new(move |parts, files| {
            let front = frontend.clone();
            let turn = run(parts, files);
            Box::pin(async move {
                let topics = front.as_ref().filter(|_| remote).and_then(|f| {
                    f.bridge
                        .topics()
                        .map(|t| (t, f.bridge.state.lock().next_thread.unwrap_or_default()))
                });
                let task = super::command_dispatch::with_telegram(front, remote, turn);
                if let Some((topics, thread)) = topics {
                    topics.scope(thread, task).await
                } else {
                    task.await
                }
            })
        })
    };
    let display_owner = Arc::new(std::sync::OnceLock::<WeakAgentQueue>::new());
    let mut hooks = QueueHooks::default();
    {
        let (owner, updates) = (display_owner.clone(), updates.clone());
        hooks.on_change = Some(Arc::new(move || {
            if let Some(queue) = owner.get().and_then(WeakAgentQueue::upgrade) {
                super::activity_display::refresh_queue_view(&queue, &updates);
            }
            Ok(())
        }));
    }
    if let Some(front) = &telegram {
        let weak = front.bridge.downgrade();
        hooks.on_telegram_start = Some(Arc::new(move |id| {
            let bridge = weak.upgrade();
            Box::pin(async move {
                if let Some(bridge) = bridge {
                    bridge.begin_queued_message(id).await
                }
                Ok(())
            })
        }));
        hooks.run_telegram_turn = Some(remote_turn(true));
    }
    let active = telegram.clone();
    let run_slash = callbacks.run_slash.clone();
    // Spawned tasks do not inherit Tokio task-local settings. Bind the UI
    // dependency when constructing a menu as well as when painting it.
    let menu_settings = state.settings.clone();
    let dispatch_owner = display_owner.clone();
    let queue = AgentQueue::new(
        state.settings.clone(),
        state.diagnostics.clone(),
        remote_turn(false),
        Arc::new(move |text| {
            let handler =
                super::command_dispatch::_run_slash(text, active.clone(), run_slash.clone());
            let queue = dispatch_owner.get().and_then(WeakAgentQueue::upgrade);
            Box::pin(with_ui_settings(menu_settings.clone(), async move {
                if let Some(queue) = queue {
                    super::command_dispatch::with_agent_queue(queue, handler).await
                } else {
                    handler.await
                }
            }))
        }),
        Arc::new(move || waiting.context().lock().waiting_for_background),
        hooks,
    );
    let _ = display_owner.set(queue.downgrade());
    // Theme changes redraw the existing session without toggling Ctrl+O
    // expansion, starting another turn or persisting a second history.
    shell.on_theme_change = Some(Arc::new({
        let state = state.clone();
        let queue = queue.downgrade();
        let updates = updates.clone();
        move |meta, new_session| {
            use super::helpers::{send_welcome, Welcome};
            use crate::interfaces::cli::ui::agent::replay::build_session_render_store_with_time;

            let run = &state.slash_state.run;
            let Some(session) = run.session() else {
                return Ok(());
            };
            let model = run.model();
            let directory = run.working_directory();
            let api = state.settings.get("active_api", "".into());
            let presenter = if !new_session && queue.upgrade().is_some_and(|queue| queue.busy()) {
                state
                    .slash_state
                    .active_preview
                    .lock()
                    .as_ref()
                    .and_then(std::sync::Weak::upgrade)
            } else {
                None
            };
            let mut store = if new_session {
                Default::default()
            } else {
                build_session_render_store_with_time(&session.lock(), 0, terminal_started)?
            };
            let replay = if let Some(presenter) = &presenter {
                let (committed, guard) = presenter.begin_stream_replay()?;
                store.items.extend(committed.items);
                Some(guard)
            } else {
                None
            };
            let expanded = state
                .slash_state
                .expanded_preview
                .load(std::sync::atomic::Ordering::Acquire);
            let width = crate::interfaces::cli::ui::terminal::term_size().0 as usize;
            let blocks = if store.is_empty() {
                Vec::new()
            } else {
                state.preview_replay_owned(&store, expanded, width)
            };
            if !new_session {
                let _ = updates.send(ShellUpdate::ReplaceTranscript(Vec::new()));
            }
            send_welcome(
                &Welcome {
                    model: if model.display_name.is_empty() {
                        &meta.model
                    } else {
                        &model.display_name
                    },
                    session: &session.lock(),
                    workdir: &directory,
                    lsp: meta.lsp,
                    mcp: meta.mcp,
                    telegram: &meta.telegram,
                    active_api: api.as_str().unwrap_or_default(),
                },
                state.settings.as_ref(),
                &updates,
                !new_session,
            );
            if !new_session {
                let _ = updates.send(ShellUpdate::EnsureStaticBlank);
            }
            for block in blocks {
                let _ = updates.send(ShellUpdate::append_history_block(block));
            }
            drop(replay);
            if let Some(presenter) = presenter {
                presenter.refresh_preview();
            }
            Ok(())
        }
    }));
    shell.on_welcome_refresh = Some(Arc::new({
        let state = state.clone();
        move |meta| {
            use super::helpers::{welcome_lines, Welcome};
            let run = &state.slash_state.run;
            let session = run.session()?;
            let session = session.lock();
            if session.message_count() != 0 {
                return None;
            }
            let api = state.settings.get("active_api", "".into());
            let directory = run.working_directory();
            Some(welcome_lines(
                &Welcome {
                    model: &meta.model,
                    session: &session,
                    workdir: &directory,
                    lsp: meta.lsp,
                    mcp: meta.mcp,
                    telegram: &meta.telegram,
                    active_api: api.as_str().unwrap_or_default(),
                },
                state.settings.as_ref(),
                true,
            ))
        }
    }));
    shell.on_edit_queued = Some(Arc::new({
        let queue = queue.downgrade();
        move || {
            queue
                .upgrade()
                .and_then(|queue| queue.pop_next_message_for_edit())
        }
    }));
    let telegram_pump = telegram.as_ref().map(|frontend| {
        let bridge = &frontend.bridge;
        let mut hooks = bridge.hooks.lock();
        let pending = queue.clone();
        hooks.is_message_pending = Some(Arc::new(move |id| pending.is_telegram_pending(id)));
        let cancel = queue.clone();
        hooks.cancel_pending_message = Some(Arc::new(move |id| cancel.cancel_telegram(id)));
        let owner = Arc::downgrade(&state);
        hooks.cancel_active_turn = Some(Arc::new(move || {
            if let Some(state) = owner.upgrade() {
                if state.interrupt_controller.active() {
                    state.interrupt_controller.cancel_active_turn();
                } else {
                    state.interrupt();
                }
            }
        }));
        let can_switch = hooks.can_switch.take();
        let busy = queue.clone();
        hooks.can_switch = Some(Arc::new(move || {
            !busy.busy() && !busy.has_pending() && can_switch.as_ref().is_none_or(|test| test())
        }));
        tokio::spawn(super::event_queue::tg_pump_with_terminal_submissions(
            queue.clone(),
            bridge.clone(),
            callbacks.refresh_appearance.clone(),
            Some(terminal_commands.clone()),
        ))
    });
    // Install hooks before enabling polling. These tasks belong to this UI,
    // not to a process-global runtime, including on early EOF and I/O errors.
    let mut startup_tasks = JoinSet::new();
    if let Some((lifecycle, _, _)) = &startup {
        let lifecycle = lifecycle.clone();
        let changes = updates.clone();
        let diagnostics = state.diagnostics.clone();
        startup_tasks.spawn(async move {
            match lifecycle.start(true).await {
                Ok((lsp, mcp)) if lsp > 0 || mcp > 0 => {
                    let _ = changes.send(ShellUpdate::StartupReady(Some((lsp, mcp)), None));
                }
                Ok(_) => {}
                Err(error) => {
                    diagnostics.record(
                        "error",
                        "terminal.integrations_start_failed",
                        &error,
                        &Default::default(),
                    );
                    let _ = changes.send(ShellUpdate::Notice(error));
                }
            }
        });
        if let Some(frontend) = telegram.clone() {
            if let Some(cancelled) = frontend.bridge.prepare_terminal_start() {
                let changes = updates.clone();
                startup_tasks.spawn(async move {
                    crate::bootstrap::telegram_frontend::start_terminal_telegram_with(
                        frontend.as_ref(),
                        frontend.bridge.connect_terminal_start(cancelled),
                    )
                    .await;
                    let info = frontend.terminal_startup_info.read().clone();
                    if let Some(info) = info.filter(|name| {
                        if !frontend.bridge.is_running() {
                            return false;
                        }
                        let state = frontend.bridge.pool_state.lock();
                        state.enabled && state.pool_status == *name
                    }) {
                        let _ = changes.send(ShellUpdate::StartupReady(None, Some(info)));
                    }
                });
            }
        }
    }
    queue.start();
    let pump = tokio::spawn(background_pump(
        queue.clone(),
        state.slash_state.clone(),
        state.background.clone(),
        state.settings.clone(),
    ));
    let ui_result = {
        let driver = async {
            if let Some((store, directory)) = startup.as_mut().and_then(|s| s.2.take()) {
                print_owned_session_history(&store, directory.as_deref(), &updates).await;
            }
            let mut immediate = JoinSet::<Result<(), String>>::new();
            let spawn_immediate = |tasks: &mut JoinSet<_>, command: String, view_only| {
                let dispatch = super::command_dispatch::with_agent_queue(
                    queue.clone(),
                    (callbacks.run_slash)(command),
                );
                tasks.spawn(with_ui_settings(
                    state.settings.clone(),
                    super::command_dispatch::with_local_view(view_only, dispatch),
                ));
            };
            let mut compression_confirmed = None;
            loop {
                let submission = tokio::select! {
                    submission=submissions.recv()=>submission,
                    outcome=immediate.join_next(),if !immediate.is_empty()=>{
                        if let Some(Ok(Err(error)))=outcome { let _=updates.send(ShellUpdate::Notice(error)); }
                        continue;
                    }
                };
                let Some(submission) = submission else {
                    break;
                };
                let local_view = local_view_for(submission.0, &submission.1);
                let (input, clipboard_markers) = match route_terminal_submission(
                    submission,
                    callbacks.refresh_appearance.as_ref(),
                ) {
                    Ok(input) => input,
                    Err(error) => {
                        let _ = updates.send(ShellUpdate::Notice(error));
                        continue;
                    }
                };
                match input {
                    Input::Exit => break,
                    Input::Interrupt => {
                        if let Some(action) = callbacks
                            .maintenance
                            .compression_interrupt(&mut compression_confirmed)
                        {
                            use super::maintenance_tasks::CompressionInterrupt;
                            let key = match action {
                                CompressionInterrupt::Confirm => Some("sh.compress_cancel_confirm"),
                                CompressionInterrupt::Cancelled => Some("sh.compress_cancelled"),
                                CompressionInterrupt::Consumed => None,
                            };
                            if let Some(key) = key {
                                let localized = Localization::new(state.settings.as_ref())
                                    .t(key, &Default::default())
                                    .unwrap_or_else(|_| key.into());
                                let _ = updates.send(ShellUpdate::Notice(localized));
                            }
                        } else if queue.busy() {
                            compression_confirmed = None;
                            state.interrupt();
                        } else if !immediate.is_empty() {
                            immediate.abort_all();
                        }
                    }
                    Input::Mode(mode) => {
                        if let Err(error) = state.runtime.set_mode(&mode) {
                            let _ = updates.send(ShellUpdate::Notice(error));
                        }
                    }
                    Input::Replay => {
                        use crate::interfaces::cli::ui::agent::replay::build_session_render_store_with_time;
                        let current = state.slash_state.run.session();
                        let count = current
                            .as_ref()
                            .map(|s| s.lock().messages.len())
                            .unwrap_or(0);
                        let expanded = super::activity_display::toggle_preview(
                            state.slash_state.expanded_preview.as_ref(),
                            state.diagnostics.as_ref(),
                            count,
                        );
                        let presenter = if queue.busy() {
                            state
                                .slash_state
                                .active_preview
                                .lock()
                                .as_ref()
                                .and_then(std::sync::Weak::upgrade)
                        } else {
                            None
                        };
                        let result = (|| {
                            let mut store = if let Some(session) = current {
                                build_session_render_store_with_time(
                                    &session.lock(),
                                    0,
                                    terminal_started,
                                )?
                            } else {
                                Default::default()
                            };
                            if let Some(presenter) = &presenter {
                                store
                                    .items
                                    .extend(presenter.committed_stream_history()?.items);
                            }
                            if !store.is_empty() {
                                let width =
                                    crate::interfaces::cli::ui::terminal::term_size().0 as usize;
                                let blocks = state.preview_replay_owned(&store, expanded, width);
                                let _ = updates.send(ShellUpdate::replace_history(blocks));
                            }
                            Ok::<_, String>(())
                        })();
                        if let Some(presenter) = presenter {
                            presenter.refresh_preview();
                        }
                        if let Err(error) = result {
                            let _ = updates.send(ShellUpdate::Notice(error.clone()));
                            state.diagnostics.record(
                                "error",
                                "terminal.replay_failed",
                                &error,
                                &Default::default(),
                            );
                        }
                    }
                    Input::Immediate(command) => {
                        spawn_immediate(
                            &mut immediate,
                            command,
                            local_view == Some(LocalView::Copy),
                        );
                    }
                    Input::Slash {
                        text,
                        interrupts_wait,
                    } => {
                        if local_view == Some(LocalView::Browse)
                            && (queue.has_pending() || queue.busy())
                        {
                            spawn_immediate(&mut immediate, text, true);
                        } else {
                            queue.submit_slash(text, false, interrupts_wait);
                        }
                    }
                    Input::Maintenance => {
                        compression_confirmed = None;
                        if !queue
                            .pending()
                            .iter()
                            .any(|item| item.text == COMPRESSION_COMMAND)
                        {
                            queue.submit_slash(COMPRESSION_COMMAND, false, false);
                        }
                    }
                    Input::BackgroundResume => {
                        if !queue
                            .pending()
                            .iter()
                            .any(|item| item.text == BACKGROUND_COMMAND)
                        {
                            queue.submit_slash(BACKGROUND_COMMAND, true, false);
                        }
                    }
                    Input::Shell(command) => {
                        let updates = updates.clone();
                        let cwd = state.slash_state.run.working_directory();
                        let processes = state.processes.clone();
                        immediate.spawn(async move {
                            run_shell_command(&command, &cwd, processes, &updates).await
                        });
                    }
                    Input::User { text, paths } => {
                        let attachments = paths
                            .into_iter()
                            .map(|path| IncomingAttachment {
                                name: path
                                    .file_name()
                                    .unwrap_or_default()
                                    .to_string_lossy()
                                    .into_owned(),
                                path,
                                is_image: true,
                            })
                            .collect();
                        queue.submit_local_user(text, attachments, clipboard_markers);
                    }
                    Input::Ignore => {}
                }
            }
            immediate.abort_all();
            while immediate.join_next().await.is_some() {}
            let _ = updates.send(ShellUpdate::Stop);
        };
        tokio::pin!(driver);
        let ui = shell.run(&mut display_updates);
        tokio::pin!(ui);
        tokio::select! {
            result=&mut ui=>result,
            _=&mut driver=>ui.await,
        }
    };
    if let Some((_, closing, _)) = startup {
        closing.send_replace(true);
    }
    startup_tasks.shutdown().await;
    pump.abort();
    let _ = pump.await;
    if let Some(task) = telegram_pump {
        task.abort();
        let _ = task.await;
    }
    queue.stop().await;
    let cleanup = finish_terminal_run(&state.slash_state, telegram.as_deref()).await;
    ui_result.map_err(|e| e.to_string()).and(cleanup)
}

/// Keep session persistence and both owned transports in the same shutdown
/// path, including when input initialization or terminal drawing fails.
pub async fn finish_terminal_run(
    state: &super::slash_handler::SlashState,
    telegram: Option<&crate::bootstrap::telegram_frontend::TelegramFrontend>,
) -> Result<(), String> {
    if let Some(frontend) = telegram {
        let mut hooks = frontend.bridge.hooks.lock();
        hooks.is_message_pending = None;
        hooks.cancel_pending_message = None;
        hooks.cancel_active_turn = None;
        hooks.can_switch = None;
    }
    state.poke_state.lock().reset();
    let save = if let Some(session) = state.run.session() {
        let repository = state.maintenance.session_service.clone();
        tokio::task::spawn_blocking(move || repository.save(&mut session.lock()))
            .await
            .map_err(|error| error.to_string())
            .and_then(|result| result)
    } else {
        Ok(())
    };
    let close = state.run.close().await;
    let telegram_close = if let Some(frontend) = telegram {
        frontend.close_for_terminal().await
    } else {
        Ok(())
    };
    save.and(close).and(telegram_close)
}
