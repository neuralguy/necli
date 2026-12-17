use super::{
    headless_root::{create_runtime_composition_with_session_observer, IntegrationFactory},
    integrations::create_terminal_integration_service,
    interactive_bootstrap::{
        compose_agent_run, create_active_poke_runner, initialize_state, resolve_startup,
    },
    telegram_frontend::compose_terminal_telegram,
    terminal_actions::bind_terminal_actions,
    terminal_launcher::bind_interactive_invocation,
    terminal_shell::{bind_terminal_shell, ShellPlatformAdapters},
};
use crate::{
    application::{
        frontend::{
            contracts::{api_session, FrontendAgentRun},
            maintenance::FrontendMaintenanceService,
        },
        tools::service::ToolService,
    },
    core::ports::settings::SettingsPort,
    infrastructure::configuration::{
        frontend::DisplaySettingsAdapter,
        paths::{BASE_DIR, SESSIONS_DIR, UI_FILE},
        settings::SettingsAdapter,
        ui::UiSettingsAdapter,
    },
    interfaces::{
        cli::{
            commands::{
                activity_display::{refresh_status_with_route, RouteHeader},
                definitions::{contracts::CommandContext, registry::command_action},
                event_queue::{
                    run_background_resume_with_route, BackgroundResumeBindings, BACKGROUND_COMMAND,
                },
                helpers::{
                    print_welcome, restore_termios, run_with_interrupt, save_termios,
                    InterruptController, Welcome,
                },
                history_display::{choose_history_start, HistoryStart},
                interactive::{InteractiveLauncher, InteractiveOptions},
                maintenance_tasks::{MaintenanceTasks, COMPRESSION_COMMAND},
                menus::settings::MenuDependencies,
                permission_policy::ConfigPermissionPolicy,
                permission_prompt::TerminalPermissionConfirmation,
                poll_interaction::TerminalInteractionPort,
                registry::COMMANDS,
                slash::{self, _handle_slash},
                slash_handler::{
                    apply_slash_result_scoped, install_history_compressor, SlashState,
                },
                terminal_runtime::{run_terminal_with_startup, TerminalCallbacks},
                terminal_state::InteractiveState,
                turn_execution::{execute_user_turn_with_status, TurnStatus},
            },
            ui::{
                agent::replay::session_history_store, configuration::legacy_read::with_ui_settings,
                notifications::DesktopNotifications, onboarding_standalone::DirectOnboardingUi,
                shell::ShellUpdate,
            },
        },
        shared::agent_queue::QueueFuture,
    },
    resources::prompts::session::COMPRESS_PROMPT,
};
use std::sync::{Arc, OnceLock};
use tokio::sync::mpsc;

/// Resolve the saved selection when each maintenance action starts, not
/// when the shell opens. Helpers must not borrow the chat's live history.
pub fn compose_terminal_maintenance(
    sessions: Arc<crate::application::frontend::session_service::FrontendSessionService>,
    settings: Arc<dyn SettingsPort>,
    make_api: super::headless_root::ApiSessionFactory,
    helpers: super::headless_root::ModelHelperFactory,
) -> FrontendMaintenanceService {
    let current = Arc::new(move || {
        let provider = settings.get("active_api", "".into());
        let model = settings.get("active_api_model", "".into());
        let session = make_api(
            provider.as_str().unwrap_or_default(),
            model.as_str().unwrap_or_default(),
        );
        helpers(Arc::new(parking_lot::Mutex::new(session)))
    });
    let recap = current.clone();
    FrontendMaintenanceService::new(
        sessions,
        Arc::new(move |source| {
            let helper = recap();
            Box::pin(async move { helper.recap(&source).await })
        }),
        Arc::new(move |prompt, action| {
            let helper = current();
            Box::pin(async move { helper.compress_history(&prompt, &action).await })
        }),
        COMPRESS_PROMPT.into(),
    )
}

/// Bind the optional helper route without changing the owner run's model,
/// configured permissions, interaction port, or working directory.
pub fn bind_terminal_reflect_helper(
    routes: Arc<crate::application::model_routes::ModelRouteResolver>,
    api: Option<super::headless_root::ApiSessionFactory>,
    factory: crate::application::frontend::contracts::AgentRunFactory,
    permission: Arc<dyn crate::core::ports::permission::PermissionPolicy>,
    interaction: Arc<dyn crate::core::ports::interaction::UserInteractionPort>,
    settings: Arc<dyn crate::core::ports::settings::SettingsPort>,
) -> crate::interfaces::cli::commands::slash_handler::ReflectRunFactory {
    use crate::application::{
        agent::{
            interactive_lifecycle::LiveDelivery, interactive_services::recorded_continuation,
            main_lifecycle::start_working_round, subagent_api::MAX_SUBAGENT_CONCURRENCY,
        },
        frontend::contracts::AgentRunOptions,
        history_mapper::restore_api_session_history,
    };
    Arc::new(move |main, session| {
        if !routes.action_uses_helper("reflect") {
            return Ok(None);
        }
        let api = api
            .as_ref()
            .ok_or("Model session factory is not composed for /reflect")?;
        let model = main.model();
        let route = routes.effective_action_route("reflect", &model.provider_id, &model.model_id);
        let helper = Arc::new(parking_lot::Mutex::new(api(
            &route.provider_id,
            &route.model_id,
        )));
        restore_api_session_history(&session.lock(), &mut helper.lock())?;
        factory(AgentRunOptions {
            provider_id: route.provider_id,
            model_id: route.model_id.clone(),
            display_name: route.model_id,
            mode: main.mode().as_str().into(),
            working_directory: main.working_directory().to_string_lossy().into_owned(),
            session: Some(session),
            api_session: Some(helper),
            permission_policy: Some(permission.clone()),
            interaction_port: Some(interaction.clone()),
            delivery: Some(Arc::new(LiveDelivery)),
            continuation: Some(Arc::new(recorded_continuation)),
            working_round: Some(Arc::new(start_working_round)),
            subagent_max_concurrency: settings
                .get("subagent.max_concurrency", MAX_SUBAGENT_CONCURRENCY.into())
                .as_i64()
                .unwrap_or(MAX_SUBAGENT_CONCURRENCY),
            background: true,
            ..Default::default()
        })
        .map(Some)
    })
}

pub fn build_terminal_invocation() -> Box<dyn InteractiveLauncher> {
    bind_interactive_invocation(|options, resume_command| {
        Box::pin(run_terminal_invocation(options, resume_command, None))
    })
}

/// Close invocation-owned resources even when startup fails before a shell is created.
pub async fn run_with_terminal_lifecycle(
    lifecycle: &Arc<crate::bootstrap::lifecycle::ApplicationLifecycle>,
    invocation: impl std::future::Future<Output = Result<(), String>>,
) -> Result<(), String> {
    let result = invocation.await;
    let cleanup = lifecycle.close().await;
    result.and(cleanup)
}

pub async fn run_terminal_invocation(
    options: InteractiveOptions,
    resume_command: String,
    bot_factory: Option<crate::interfaces::telegram::bridge::BotFactory>,
) -> Result<(), String> {
    run_terminal_invocation_with_session_observer(options, resume_command, bot_factory, None).await
}
/// Scope an optional persistence observer to the repository created by this terminal.
pub async fn run_terminal_invocation_with_session_observer(
    options: InteractiveOptions,
    resume_command: String,
    bot_factory: Option<crate::interfaces::telegram::bridge::BotFactory>,
    session_observer: Option<crate::infrastructure::persistence::session_payloads::SessionObserver>,
) -> Result<(), String> {
    let appearance = Arc::new(UiSettingsAdapter::new(
        Arc::new(SettingsAdapter::for_invocation(None)),
        UI_FILE.clone(),
    ));
    let settings: Arc<dyn SettingsPort> = appearance.clone();
    let integration_owner = Arc::new(OnceLock::new());
    let owner = integration_owner.clone();
    let (closing, closed) = tokio::sync::watch::channel(false);
    let integrations: IntegrationFactory = Arc::new(move |registry| {
        let service = create_terminal_integration_service(registry, closed.clone());
        let _ = owner.set(service.clone());
        service
    });
    let composition = create_runtime_composition_with_session_observer(
        settings.clone(),
        integrations,
        None,
        session_observer,
    );
    run_with_terminal_lifecycle(&composition.lifecycle,with_ui_settings(settings.clone(),async{
        let onboarding=DirectOnboardingUi;
        let Some(startup)=resolve_startup(&options,&composition,&onboarding).await? else{return Ok(());};
        let resume = options.resume.as_deref().filter(|id| !id.is_empty());
        let history_start=if let Some(id)=resume {
            choose_history_start(&composition.container.session_service,id,settings.as_ref(),&onboarding).await?
        }else{HistoryStart::None};
        crate::interfaces::cli::ui::clipboard::cleanup_old_images(
            &BASE_DIR.join("clipboard_images"), 24,
        );
        let Some((session,initial_api))=initialize_state(&composition,&startup,resume)? else {
            return Ok(());
        };
        // Keep pre-shell notices available on redirected output. Only a
        // real interactive session needs to enter raw terminal mode.
        if !crate::core::ports::onboarding::OnboardingUi::available(&onboarding) {
            return Err(super::interactive_bootstrap::TTY_REQUIRED.into());
        }
        let directory=startup.working_directory.clone();
        // A restored conversation replaces the welcome screen. Use the same
        // styled replay renderer as Ctrl+O: a plain-text summary drops worked
        // rounds, input padding, Markdown panels and tool presentation.
        let restored = resume.is_some() && !initial_api.lock().messages.is_empty();
        let initial_history = if restored {
            let clipboard_dir = composition.container.session_service.location(&session,false)
                .ok().map(|directory|directory.join("clipboard_images"));
            Some((session_history_store(&session, history_start)?, clipboard_dir))
        } else { None };
        let diagnostics=composition.container.runtime.diagnostics.clone();
        let display=Arc::new(DisplaySettingsAdapter::new(settings.clone()));
        let slash_commands=COMMANDS.iter().filter(|cmd|cmd.completable).map(|cmd|(cmd.name.into(),cmd.desc_key.into())).collect();
        let audio_settings=settings.clone();
        let shell_factory=bind_terminal_shell(settings.clone(),display.clone(),slash_commands,BASE_DIR.join("history"),ShellPlatformAdapters {
            latex_converter: Some(Arc::new(|text| Ok(crate::infrastructure::latex::convert_latex_fragment(text)))),
            clipboard_image_reader:Some(Arc::new(|path|Ok(crate::infrastructure::clipboard::read_pillow_clipboard_image(path)))),
            record_audio:Some(Arc::new(|stop|Box::pin(crate::infrastructure::audio_capture::record_microphone(stop)))),
            transcribe_audio:Some(Arc::new(move|key,bytes|{
                let settings=audio_settings.clone();
                Box::pin(async move{crate::infrastructure::providers::groq_transcription::transcribe_audio(settings.as_ref(),&key,"dictation.wav",&bytes).await})
            })),
        },diagnostics.clone());
        let (mut shell,submissions)=shell_factory(directory.clone());
        shell.attachment_directory=Some(SESSIONS_DIR.join(&session.id).join("clipboard_images"));
        let focused=shell.focused.clone();
        let route_header=Arc::new(RouteHeader::new(shell.status_refresh.clone()));
        let (updates,display_updates)=mpsc::unbounded_channel();
        let confirmation=Arc::new(TerminalPermissionConfirmation{
            permissions:composition.permissions.clone(),diagnostics:diagnostics.clone(),shell:updates.clone(),
        });
        let permission_policy=Arc::new(ConfigPermissionPolicy::new(composition.permissions.clone(),confirmation));
        let interaction_port=Arc::new(TerminalInteractionPort{updates:updates.clone()});
        composition.lifecycle.attach_runtime(composition.container.runtime.clone())?;
        // The shared lifecycle starts in the shell's task scope. Local input
        // and menus must not wait for MCP initialization or bot handshakes.
        let turn_lifecycle=composition.lifecycle.clone();
        let providers=composition.provider_bundle.providers.clone();
        let usage_providers=providers.list_providers().into_iter()
            .filter(|provider|provider.descriptor.capabilities.usage_reporting&&provider.authenticated)
            .map(|provider|provider.descriptor.id).collect();
        composition.lifecycle.start_maintenance(Some(providers),usage_providers,None);

        let run=compose_agent_run(&composition,&startup,session,initial_api,permission_policy.clone(),interaction_port.clone())?;
        let terminal_diagnostics = diagnostics.clone();
        let mut termios = save_termios(terminal_diagnostics.as_ref());
        let provider_registry=composition.provider_bundle.registry.clone();
        let services=Arc::new(composition.container.frontend_services(
            run.clone(), composition.provider_bundle.providers.clone(),
            Arc::new(ToolService::new(composition.container.runtime.tool_catalog.clone(), settings.clone())),
            integration_owner.get().ok_or("Terminal integrations not composed")?.clone(),
            settings.clone(), Some(composition.permissions.clone()),
            Arc::new(move||provider_registry.invalidate_provider_instances()),None,
            Some(crate::bootstrap::terminal_shell::bind_terminal_mode(updates.clone())),
        ));
        let telegram = compose_terminal_telegram(services.clone(), &composition, &directory.to_string_lossy(), run.clone(), bot_factory).ok();
        if let Some(active) = run.session() {
            let session = active.lock();
            print_welcome(&Welcome {
                model: &startup.model_label, session: &session, workdir: &directory, lsp: 0, mcp: 0,
                telegram:"", active_api:&startup.provider_id,
            }, settings.as_ref(), diagnostics.as_ref(), &updates);
        }
        let maintenance = compose_terminal_maintenance(
            services.sessions.clone(), settings.clone(),
            composition.make_api_session.clone(), composition.make_helpers.clone(),
        );
        let notification=Arc::new(DesktopNotifications::new(settings.clone(),services.background.clone(),diagnostics.clone()));
        let menu=Arc::new(MenuDependencies{
            settings:settings.clone(),runtime:services.runtime.clone(),display,tools:services.tools.clone(),notification:notification.clone(),integrations:services.integrations.clone(),user_prompts:composition.user_prompts.clone(),providers:services.providers.clone(),
            extensions:Default::default(),
        });
        let actions = bind_terminal_actions(settings.clone(), updates.clone(), services.providers.clone(), services.runtime.clone(),menu,composition.permissions.clone(),services.git.clone(),diagnostics.clone());
        let poke=create_active_poke_runner(run.clone(),&composition);
        let maintenance_tasks = MaintenanceTasks::default();
        let turn_maintenance = maintenance_tasks.clone();
        let slash_maintenance = maintenance_tasks.clone();
        let turn_providers = services.providers.clone();
        let turn_ui: Arc<dyn crate::interfaces::cli::commands::definitions::contracts::CommandUi> = actions.ui.clone();
        let turn_ready: Arc<dyn Fn() + Send + Sync> = {
            let submitter = shell.submissions.clone();
            Arc::new(move || {
                let _ = submitter.send((crate::interfaces::cli::ui::submissions::SUBMIT_MAINTENANCE, String::new()));
            })
        };
        let state = Arc::new(SlashState {
            expanded_preview: Default::default(),
            active_preview: Default::default(),
            plan_expansion: Default::default(),
            mascot_hooks: crate::interfaces::cli::commands::agent_presentation::terminal_mascot_hooks(
                settings.clone(), updates.clone()
            ),

            processes: composition.background.clone(),
            background: services.background.clone(),
            background_resume_blocked: Default::default(),
            run: run.clone(), maintenance, permissions: composition.permissions.clone(), updates: updates.clone(),
            poke, poke_state: Default::default(),
        });
        install_history_compressor(&state);
        if restored {
            if let Some(session) = run.session() {
                // As on a /sessions switch, restore the active checklist after
                // replay. Waiting until the first new turn hides it on resume.
                let presenter = crate::interfaces::cli::commands::agent_presentation::TerminalPresentation::new(
                    session, run.context(), settings.clone(), updates.clone(), diagnostics.clone(),
                );
                presenter.bind_processes(&state.processes);
                presenter.bind_expanded_preview(state.expanded_preview.clone());
                presenter.bind_plan_expansion(state.plan_expansion.clone());
                presenter.refresh_preview();
            }
        }
        let mentor_controller = {
            use crate::bootstrap::mentor::{make_mentor_session_factory, MentorFactoryConfig};
            use crate::interfaces::cli::{commands::mentor_review::{view_control_factory, TerminalMentor},ui::shell_output::TerminalMentorShell};
            let factory = make_mentor_session_factory(MentorFactoryConfig {
                registry: composition.registry.clone(), settings: settings.clone(),
                hooks: composition.container.hooks.clone(), diagnostics: diagnostics.clone(),
                cancellation_factory: composition.cancellation_factory.clone(),
                background_process_control: composition.background.clone(),
                model_gateway: composition.container.runtime.model_gateway.clone(),
                prompt_assembler_factory: composition.container.prompt_assembler_factory.clone(),
                prompt_builder: composition.container.prompt_builder.clone(),
                scratch_root: composition.scratch_root.clone()
            });
            TerminalMentor::new(factory, view_control_factory(composition.cancellation_factory.clone()), TerminalMentorShell::new(updates.clone()))
        };
        let mentor_for_turn = mentor_controller.clone();
        let mentor_for_slash = mentor_controller.clone();
        let mentor_services = services.clone();
        let interrupt_controller = Arc::new(InterruptController::default());
        let reflect = Arc::new(crate::interfaces::cli::commands::slash_handler::ReflectBindings {
            interrupt: interrupt_controller.clone(),
            make_helper: bind_terminal_reflect_helper(
                composition.routes.clone(), Some(composition.make_api_session.clone()),
                services.create_agent_run.clone(), permission_policy.clone(),
                interaction_port.clone(), settings.clone(),
            ),
        });
        let turn_interrupt = interrupt_controller.clone();
        let turn_state=state.clone();
        let pump_state=state.clone();
        let background=services.background.clone();
        let (turn_sessions,turn_diagnostics,turn_settings)=(services.sessions.clone(),services.diagnostics.clone(),settings.clone());
        let frontend_runtime=services.runtime.clone();
        let turn_header=route_header.clone();
        let turn=Arc::new(move|parts:Vec<String>,files:Vec<crate::core::models::telegram::IncomingAttachment>|{
            let lifecycle=turn_lifecycle.clone();
            let state=turn_state.clone();
            let interrupt = turn_interrupt.clone();
            let header=turn_header.clone();
            let (mentor,mentor_services) = (mentor_for_turn.clone(),mentor_services.clone());
            let (notification,focused)=(notification.clone(),focused.clone());
            let (sessions,diagnostics,settings)=(turn_sessions.clone(),turn_diagnostics.clone(),turn_settings.clone());
            let (tasks,providers,ui,ready)=(turn_maintenance.clone(),turn_providers.clone(),turn_ui.clone(),turn_ready.clone());
            Box::pin(async move {
                use crate::interfaces::cli::commands::activity_display::{set_activity_status, notify_turn_done_with};
                set_activity_status(state.run.as_ref(), "working", settings.as_ref(), diagnostics.as_ref());
                let count = state.run.session().map(|session| session.lock().message_count()).unwrap_or_default() + 1;
                tasks.maybe_launch_recap(state.run.as_ref(), &state.maintenance, count, diagnostics.clone());
                let session = state.run.session().ok_or("Terminal run has no active session")?;
                let remote = crate::interfaces::cli::commands::command_dispatch::current_telegram()
                    .is_some_and(|(_, remote)| remote);
                let user_text = parts.join("\n");
                if !remote {
                    if let Err(error) = mentor.before_turn(state.as_ref(), mentor_services.as_ref(), &user_text) {
                        diagnostics.record("warning", "mentor.prepare_failed", &error, &Default::default());
                    }
                }
                let refresh_status = || {
                    refresh_status_with_route(
                        state.run.as_ref(), providers.as_ref(),
                        settings.clone(), diagnostics.clone(), &state.updates, "", Some(&header),
                    );
                };
                let work = async {
                    // Await the same in-flight startup, not a second connection.
                    // Keep the wait inside the interruptible turn so Ctrl+C works.
                    lifecycle.start(true).await?;
                    execute_user_turn_with_status(
                        &state, sessions.as_ref(), parts, files, diagnostics.clone(), settings.clone(),
                        TurnStatus { repaint: &refresh_status, header: Some(&header) },
                    ).await
                };
                let (outcome,elapsed,cancelled) = match run_with_interrupt(work,session.clone(),Some(state.run.context()),sessions.clone(),interrupt.as_ref(),None).await {
                    Ok((_,elapsed,cancelled)) => (Ok(()),Some(elapsed),cancelled),
                    Err(error) => (Err(error),None,false),
                };
                let background_waiting = state.run.context().lock().waiting_for_background;
                let blocked = cancelled || outcome.is_err() || !background_waiting;
                state.background_resume_blocked.store(blocked, std::sync::atomic::Ordering::Relaxed);
                if !blocked {
                    if let Some(event) = state.background.get_finish_event() { event.set(); }
                }
                if let Some(active)=state.run.session().filter(|active|!Arc::ptr_eq(active,&session)) {
                    let services = sessions.clone();
                    let saved = tokio::task::spawn_blocking(move||services.save(&mut active.lock())).await;
                    if !matches!(saved, Ok(Ok(()))) {
                        diagnostics.record("warning","terminal.session_save_failed","Could not save the switched session",&Default::default());
                    }
                }
                if cancelled {
                    if let Some((frontend,_)) = crate::interfaces::cli::commands::command_dispatch::current_telegram() {
                        if frontend.bridge.is_running() { frontend.bridge.end_turn(false).await; }
                    }
                    let _ = state.updates.send(ShellUpdate::Stream(String::new()));
                    let _ = state.updates.send(ShellUpdate::ProjectedLines(vec![]));
                }
                set_activity_status(
                    state.run.as_ref(),
                    crate::interfaces::cli::commands::activity_display::turn_activity_outcome(background_waiting, cancelled || outcome.is_err()),
                    settings.as_ref(),
                    diagnostics.as_ref(),
                );
                if let Err(error) = &outcome {
                    diagnostics.record(
                        "error",
                        "terminal.turn_failed",
                        "Interactive turn failed",
                        serde_json::json!({"error":error}).as_object().unwrap(),
                    );
                    // This is a persistent transcript block, not a transient
                    // input hint. The shell stays available for /api or /help.
                    let _ = state.updates.send(ShellUpdate::AgentError(error.clone()));
                } else {
                    if !cancelled {
                        if remote {
                            if let Err(error)=mentor.before_turn(state.as_ref(),mentor_services.as_ref(),&user_text) {
                                diagnostics.record("warning","mentor.prepare_failed",&error,&Default::default());
                            }
                        }
                        if let Err(error)=mentor.after_turn(state.clone(),mentor_services.as_ref(),ui.clone(),interrupt.clone()).await {
                            diagnostics.record("warning","mentor.review_failed",&error,&Default::default());
                        }
                        if let Err(error) = tasks.maybe_auto_compress(state.run.as_ref(), state.maintenance.clone(), providers.as_ref(), settings.clone(), diagnostics.clone(), ui, ready) {
                        diagnostics.record("warning", "terminal.auto_compress_failed", &error, &Default::default());
                    }}
                    notify_turn_done_with(
                        state.run.as_ref(), diagnostics.as_ref(), elapsed,
                        focused.load(std::sync::atomic::Ordering::Relaxed), cancelled,
                        |elapsed, focused, cancelled| {
                            notification.notify_turn_finished(elapsed, focused, std::time::Instant::now(), cancelled, false);
                            Ok(())
                        }
                    );
                }
                // Do not wait for the background status poll to show the final
                // usage counters after a fast tool response or a denied call.
                refresh_status();
                tasks.schedule_recap_output(settings, diagnostics, state.updates.clone());
                outcome
            }) as QueueFuture
        });
        let repositories: Arc<dyn crate::core::ports::update::UpdateService> = Arc::new(
            crate::infrastructure::update::RepositoryUpdateService {
                repo_dir: crate::infrastructure::persistence::settings_store::compiled_checkout_root()
                    .to_owned(),
                state_file: BASE_DIR.join("update_check.json"),
                settings: settings.clone(),
                diagnostics: diagnostics.clone(),
            });
        let update_check = {
            let service = repositories.clone();
            tokio::task::spawn_blocking(move || service.check())
        };
        let probe = tokio::spawn(crate::interfaces::cli::commands::update_ui::startup_check(
            Some(update_check), repositories, settings.clone(), actions.ui.clone(), diagnostics.clone()
        ));
        let insights_tasks = Arc::new(crate::interfaces::cli::commands::menus::insights::InsightsTasks::default());
        let insight_actions = {
            let agent = run.clone();
            let helpers = composition.make_helpers.clone();
            let analyze: crate::bootstrap::insights::AnalyzeInsights = Arc::new(move |prompt, schema| {
                let agent = agent.clone();
                let helpers = helpers.clone();
                Box::pin(async move {
                    let session = api_session(agent.conversation().as_ref())?;
                    helpers(session).insights(&prompt, schema.as_object()).await
                })
            });
            crate::bootstrap::terminal_actions::bind_terminal_insights(
                services.sessions.session_service.clone(), Some(analyze), BASE_DIR.join("insights"),
                settings.clone(), actions.ui.clone(),
            )
        };
        let insights_for_slash = insights_tasks.clone();
        let telegram_menu = telegram.as_ref().map(|frontend| frontend.bridge.clone());
        let services_for_status = services.providers.clone();
        let diagnostics_for_status = diagnostics.clone();
        let menu_lifecycle = composition.lifecycle.clone();
        let slash_header=route_header.clone();
        let slash=Arc::new(move|command:String|{
            let header=slash_header.clone();
            let (state, services) = (state.clone(), services.clone());
            let ui=actions.ui.clone();
            let pending_maintenance = slash_maintenance.clone();
            let active_mentor = mentor_for_slash.clone();
            let reflect = reflect.clone();
            let default_settings_action=actions.settings_action.clone();
            let reports = insight_actions.open_reports.clone();
            let settings_action: crate::interfaces::cli::commands::definitions::contracts::FollowupAction = Arc::new(move |name| {
                if name == "insights_reports" { reports(name) } else { default_settings_action(name) }
            });
            let default_menu = actions.menu_action.clone();
            let telegram_bridge = telegram_menu.clone();
            let menu_ui = ui.clone();
            let menu_services = services.clone();
            let menu_state = state.clone();
            let menu_mentor = active_mentor.clone();
            let menu_insights = insights_for_slash.clone();
            let menu_generate = insight_actions.generate.clone();
            let startup = menu_lifecycle.clone();
            let menu_action: crate::interfaces::cli::commands::definitions::contracts::MenuAction = Arc::new(move |name, rest| {
                let bridge = telegram_bridge.clone();
                let lifecycle = startup.clone();
                let mentor = menu_mentor.clone();
                let (insights, generate) = (menu_insights.clone(), menu_generate.clone());
                let (services, state, ui, fallback) = (menu_services.clone(), menu_state.clone(), menu_ui.clone(), default_menu.clone());
                Box::pin(async move {
                    use crate::interfaces::cli::commands::menus::{agents::agents_interactive, stats::stats_interactive, telegram::telegram_interactive};
                    if matches!(name.as_str(), "mcp" | "lsp" | "plugin") {
                        lifecycle.start(true).await?;
                    }
                    match name.as_str() {
                        "telegram" => telegram_interactive(bridge, services.settings.clone(), ui, services.diagnostics.clone()).await?,
                        "tasks" => {
                            let session = state.run.session().ok_or("Terminal run has no active session")?;
                            let _ = state.updates.send(ShellUpdate::Tasks(session));
                        }
                        "stats" => {
                            let session = state.run.session().ok_or("Terminal run has no active session")?;
                            let model = services.runtime.model_label();
                            stats_interactive(session, rest.parse().ok(), &model, services.sessions.clone(), services.model_stats.clone(),
                                services.diagnostics.clone(), Some(&state.updates), services.settings.clone(), ui.as_ref()).await?;
                        }
                        "plan" => crate::interfaces::cli::commands::command_dispatch::toggle_terminal_plan(
                            &state, services.settings.clone(), ui.as_ref()
                        )?,
                        "mentor" => return mentor.menu(services.as_ref(), ui).await,
                        "insights_generate" => {
                            crate::interfaces::cli::commands::menus::insights::insights_interactive(
                                insights.as_ref(),generate.ok_or("Insight generation is not composed for this terminal run")?,services.settings.clone(),ui
                            ).await?;
                        }
                        "plugin" => {
                            let manager = services.plugins.clone().ok_or("Plugin manager is not configured")?;
                            let integration = services.integrations.clone();
                            let skills = state.run.context().lock().skills.clone();
                            let menu = crate::interfaces::cli::commands::menus::plugins::PluginMenu {
                                manager, skills, settings: services.settings.clone(), ui,
                                reconnect: Arc::new(move || integration.lock().reconnect_mcp(None).map(|_| ()).map_err(|err| err.to_string())),
                            };
                            return menu.interactive(&rest).await;
                        }
                        "agents" => {
                            if let Some(presets) = services.presets.clone() {
                                agents_interactive(presets, services.tools.as_ref(), services.providers.as_ref(), services.settings.clone(), ui.as_ref()).await?;
                            }
                        }
                        _ => return fallback(name, rest).await,
                    }
                    Ok(Default::default())
                })
            });
            Box::pin(async move{
                if command==COMPRESSION_COMMAND {
                    pending_maintenance.apply_pending_round_compress(state.run.clone(), &state.maintenance,
                        services.diagnostics.as_ref(), ui.as_ref()).await?;
                    return Ok(());
                }
                if command==BACKGROUND_COMMAND {
                    let bindings = BackgroundResumeBindings {
                        sessions:services.sessions.clone(),
                        settings:services.settings.clone(),
                        diagnostics:services.diagnostics.clone(),
                        interrupt:reflect.interrupt.clone(),
                    };
                    if run_background_resume_with_route(&state,services.background.as_ref(),Some(&bindings),Some(&header)).await? {
                        if let Err(error)=active_mentor.after_turn(state.clone(),services.as_ref(),ui.clone(),reflect.interrupt.clone()).await {
                            services.diagnostics.record("warning","mentor.review_failed",&error,&Default::default());
                        }
                        pending_maintenance.schedule_recap_output(services.settings.clone(),services.diagnostics.clone(),state.updates.clone());
                    }
                    return Ok(());
                }
                let context=CommandContext{
                    command_name:String::new(), model:services.runtime.model_label(),
                    session:state.run.session().ok_or("Terminal run has no active session")?,
                    skills:state.run.context().lock().skills.clone(), rest:String::new(),
                    sessions:services.sessions.clone(), providers:services.providers.clone(),
                    pinned:services.pinned.clone(), diagnostics:services.diagnostics.clone(),
                    settings:services.settings.clone(), runtime:services.runtime.clone(), ui,
                    actions:command_action, settings_action:Some(settings_action), menu_action:Some(menu_action),
                };
                let result = async {
                    if let Some(action) = command.strip_prefix(crate::interfaces::cli::commands::event_queue::TELEGRAM_ACTION_PREFIX) {
                        return crate::interfaces::cli::commands::command_dispatch::_apply_tg_action(&state, &context, action).await;
                    }
                    if crate::interfaces::cli::commands::command_dispatch::local_view_only() {
                        // This callback cannot apply slash effects or participate in a
                        // menu handoff while another operation owns the queue.
                        _handle_slash(&command, context.clone()).await?;
                        return Ok(());
                    }
                    let mut action = crate::interfaces::cli::ui::shell::with_menu_chain(
                        &state.updates, slash::dispatch(&command, context.clone(), true),
                    ).await?;
                    if std::mem::take(&mut action.do_reflect) {
                        crate::interfaces::cli::commands::slash_handler::run_reflect_for_terminal(
                            state.as_ref(), &context, reflect.as_ref()
                        ).await;
                    }
                    let before = context.session.lock().id.clone();
                    let result = apply_slash_result_scoped(action, &context, state.as_ref(), None, Some(&pending_maintenance)).await;
                    if state.run.session().is_some_and(|session| session.lock().id != before) {
                        active_mentor.clear();
                        pending_maintenance.close().await;
                    }
                    result
                }.await;
                if let Err(error) = result {
                    crate::interfaces::cli::commands::command_dispatch::report_slash_failure(
                        &command, &error, context.diagnostics.as_ref(), context.ui.as_ref()
                    );
                }
                Ok(())
            }) as QueueFuture
        });
        let interactive=Arc::new(InteractiveState{
            interrupt_controller,
            slash_state:pump_state,runtime:frontend_runtime,background,processes:composition.background.clone(),
            settings:settings.clone(),diagnostics,
        });
        let status_watch = {
            let refresh = shell.status_refresh.clone();
            let slash_state = interactive.slash_state.clone();
            let (run, providers, settings, diagnostics, updates) = (
                run.clone(), services_for_status, settings.clone(), diagnostics_for_status, updates.clone()
            );
            tokio::spawn(async move {
                let mut ticker = tokio::time::interval(std::time::Duration::from_millis(600));
                loop {
                    let clock_tick = tokio::select! {
                        _ = ticker.tick() => true,
                        _ = refresh.notified() => false,
                    };
                    refresh_status_with_route(
                        run.as_ref(), providers.as_ref(), settings.clone(), diagnostics.clone(), &updates, "", Some(&route_header),
                    );
                    if clock_tick {
                        // Keep the existing weak owner and publish while it is
                        // still selected, not after a new turn takes its slot.
                        let owner = slash_state.active_preview.lock();
                        if let Some(preview) = owner.as_ref().and_then(std::sync::Weak::upgrade) {
                            preview.refresh_waiting_time();
                        }
                    }
                }
            })
        };
        let outcome = run_terminal_with_startup(
            shell,submissions,display_updates,interactive,
            TerminalCallbacks{run_turn:turn,run_slash:slash, telegram, maintenance:maintenance_tasks.clone(),refresh_appearance:Arc::new(move||appearance.refresh_appearance())},
            Some((composition.lifecycle.clone(), closing, initial_history))
        ).await;
        if outcome.is_err() { restore_termios(&mut termios, terminal_diagnostics.as_ref()); }
        mentor_controller.clear();
        maintenance_tasks.close().await;
        insights_tasks.close().await;
        status_watch.abort();
        probe.abort();
        // The native surface has already restored input mode and erased
        // its prompt by this point. Print a single copyable resume command
        // for the active session, only after it has been saved successfully.
        if outcome.is_ok() {
            if let Some(session) = run.session() {
                let id = session.lock().id.clone();
                print_resume_hint(&resume_command, &id, settings.as_ref())?;
            }
        }
        outcome
    })).await
}

fn print_resume_hint(prefix: &str, id: &str, settings: &dyn SettingsPort) -> Result<(), String> {
    use crate::interfaces::cli::ui::configuration::themes;
    use crate::interfaces::shared::localization::Localization;
    use std::io::{self, Write};

    let strong = themes::ansi_style("strong", Some(settings)).unwrap_or_default();
    let accent = themes::t("accent", Some(settings))
        .and_then(|color| themes::ansi_24bit(&color))
        .map(|code| format!("\x1b[{code}m"))
        .unwrap_or_default();
    let command = format!("{strong}{accent}{prefix} {id}\x1b[0m");
    let values = serde_json::json!({"cmd":command});
    let notice =
        Localization::new(settings).t("common.resume_hint", values.as_object().unwrap())?;
    let mut output = io::stdout().lock();
    writeln!(output, "\r{notice}")
        .and_then(|_| output.flush())
        .map_err(|error| error.to_string())
}
