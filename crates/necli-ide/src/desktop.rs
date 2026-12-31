use necli_application::{
    agent::runner::AgentRun,
    frontend::{
        contracts::{api_session, FrontendAgentRun},
        maintenance::FrontendMaintenanceService,
    },
};
use necli_infra::configuration::{frontend::DisplaySettingsAdapter, paths::BASE_DIR};
use necli_presentation::{
    commands::{
        definitions::{
            contracts::{CommandContext, CommandUi, FollowupAction, MenuAction, SlashResult},
            interactive,
            registry::command_action,
            session as session_actions,
        },
        insights,
        maintenance_tasks::MaintenanceTasks,
        mentor::{self, make_mentor_session_factory, Mentor},
        mentor_review::{configure_review, MentorReview},
        menus::{agents::agents_interactive, plugins::PluginMenu, settings::MenuDependencies},
        models::activate_model,
        settings_menu::bind_command_menus,
    },
    notifications::DesktopNotifications,
};
use necli_resources::prompts::session::COMPRESS_PROMPT;
use necli_runtime::{
    composition::RuntimeComposition,
    frontend::RuntimeServices,
    integrations::RuntimeIntegrationService,
    interactive::{create_active_poke_runner, poke_context},
    mentor::MentorWorkers,
};
use necli_telegram_bridge::{
    composition::compose_telegram_bridge, frontend::TelegramFrontend,
    pool_menu::telegram_interactive,
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::Arc;

mod statistics;

pub struct Desktop {
    pub run: Arc<AgentRun>,
    pub services: Arc<RuntimeServices>,
    pub telegram: Arc<TelegramFrontend>,
    pub maintenance: Arc<FrontendMaintenanceService>,
    pub review: Arc<MentorReview>,
    pub notifications: Arc<DesktopNotifications>,
    pub tasks: MaintenanceTasks,
    poke: Mutex<Vec<(String, String)>>,
}

impl Desktop {
    pub fn new(
        c: &RuntimeComposition,
        run: Arc<AgentRun>,
        integrations: Arc<RuntimeIntegrationService>,
        directory: &str,
    ) -> Result<Self, String> {
        let services = c.frontend_services(run.clone(), integrations, None);
        let telegram = compose_telegram_bridge(
            services.clone(),
            c.user_prompts.clone(),
            c.background.clone(),
            directory,
            run.clone(),
            None,
        )?;
        let make_api = c.make_api_session.clone();
        let helpers = c.make_helpers.clone();
        let owner = run.clone();
        let current = Arc::new(move || {
            let model = owner.model();
            helpers(Arc::new(Mutex::new(make_api(
                &model.provider_id,
                &model.model_id,
            ))))
        });
        let recap = current.clone();
        let maintenance = Arc::new(FrontendMaintenanceService::new(
            services.sessions.clone(),
            Arc::new(move |source| {
                let h = recap();
                Box::pin(async move { h.recap(&source).await })
            }),
            Arc::new(move |prompt, action| {
                let h = current();
                Box::pin(async move { h.compress_history(&prompt, &action).await })
            }),
            COMPRESS_PROMPT.into(),
        ));
        let weak = Arc::downgrade(&run);
        let sessions = services.sessions.clone();
        run.context.lock().history_compressor = Some(Arc::new(move |text| {
            let weak = weak.clone();
            let sessions = sessions.clone();
            Box::pin(async move {
                let run = weak.upgrade().ok_or("Session closed")?;
                let (_, stats) = sessions.compress_active_history(run, &text).await?;
                Ok(Some(stats))
            })
        }));
        let notifications = Arc::new(DesktopNotifications::new(
            services.settings.clone(),
            services.background.clone(),
            services.diagnostics.clone(),
        ));
        Ok(Self {
            run,
            services,
            telegram,
            maintenance,
            notifications,
            tasks: Default::default(),
            review: Default::default(),
            poke: Default::default(),
        })
    }
    pub fn clear_session(&self) {
        self.poke.lock().clear();
        self.review.clear_mentor();
    }

    pub fn prepare_review(
        &self,
        c: &RuntimeComposition,
        text: &str,
    ) -> Result<Option<String>, String> {
        self.review.clear_mentor();
        if c.settings.get("mentor_enabled", false.into()) != true {
            return Ok(None);
        }
        let Some((provider_id, model_id, model_label)) =
            mentor::_resolve_saved_model(self.services.as_ref())
        else {
            return Err("Mentor model is not available".into());
        };
        let factory = make_mentor_session_factory(
            c.settings.clone(),
            c.cancellation_factory.clone(),
            MentorWorkers::from(c).factory(),
        );
        let maintenance = self.maintenance.clone();
        let session = factory(
            Mentor {
                provider_id,
                model_id: model_id.clone(),
                model_label,
            },
            &self.run.working_directory().to_string_lossy(),
            Arc::new(move |source, action| {
                let service = maintenance.clone();
                Box::pin(async move { service.generate_compression(&source, &action).await })
            }),
            &self.run.context,
        )?;
        self.review.bind(text.into(), session);
        Ok(Some(model_id))
    }

    pub async fn maintain(&self, ui: Arc<dyn CommandUi>) -> Result<(), String> {
        let s = &self.services;
        self.tasks.maybe_auto_compress(
            self.run.as_ref(),
            self.maintenance.as_ref().clone(),
            s.providers.as_ref(),
            s.settings.clone(),
            s.diagnostics.clone(),
            ui.clone(),
            Arc::new(|| {}),
        )?;
        self.tasks.finish_generation(ui.as_ref()).await?;
        self.tasks
            .apply_pending_round_compress(
                self.run.clone(),
                self.maintenance.as_ref(),
                s.diagnostics.as_ref(),
                ui.as_ref(),
            )
            .await?;
        Ok(())
    }

    pub async fn dispatch(
        &self,
        c: &RuntimeComposition,
        ui: Arc<dyn CommandUi>,
        action: &str,
    ) -> Result<Value, String> {
        let s = &self.services;
        let menu = Arc::new(MenuDependencies {
            settings: s.settings.clone(),
            runtime: s.runtime.clone(),
            display: Arc::new(DisplaySettingsAdapter::new(s.settings.clone())),
            tools: s.tools.clone(),
            integrations: s.integrations.clone(),
            user_prompts: c.user_prompts.clone(),
            providers: s.providers.clone(),
            notification: self.notifications.clone(),
            extensions: Default::default(),
        });
        let (settings_menu, default_menu) = bind_command_menus(
            menu,
            ui.clone(),
            c.permissions.clone(),
            s.diagnostics.clone(),
        );
        let settings_action: FollowupAction = {
            let ui = ui.clone();
            let settings = s.settings.clone();
            Arc::new(move |name| {
                if name == "insights_reports" {
                    Box::pin(insights::bind_insights_reports_menu(
                        BASE_DIR.join("insights"),
                        settings.clone(),
                        ui.clone(),
                    ))
                } else {
                    settings_menu(name)
                }
            })
        };
        let session = self.run.session().ok_or("No active session")?;
        let helpers = c.make_helpers.clone();
        let owner = self.run.clone();
        let analyze: insights::AnalyzeInsights = Arc::new(move |prompt, schema| {
            let h = helpers.clone();
            let run = owner.clone();
            Box::pin(async move {
                let session = api_session(run.conversation().as_ref())?;
                h(session).insights(&prompt, schema.as_object()).await
            })
        });
        let generate = insights::bind_insights_generation(
            s.sessions.session_service.clone(),
            analyze,
            BASE_DIR.join("insights"),
            s.settings.clone(),
        );
        if matches!(action, "mcp" | "lsp" | "plugin") {
            c.lifecycle.start(true).await?;
        }
        let menu_action: MenuAction = {
            let ui = ui.clone();
            let s = s.clone();
            let run = self.run.clone();
            let bridge = self.telegram.bridge.clone();
            let review = self.review.clone();
            let session = session.clone();
            Arc::new(move |name, rest| {
                let ui = ui.clone();
                let s = s.clone();
                let run = run.clone();
                let bridge = bridge.clone();
                let review = review.clone();
                let session = session.clone();
                let fallback = default_menu.clone();
                let generate = generate.clone();
                Box::pin(async move {
                    match name.as_str() {
                        "tg" | "telegram" => {
                            telegram_interactive(
                                Some(bridge),
                                s.settings.clone(),
                                ui,
                                s.diagnostics.clone(),
                            )
                            .await?
                        }
                        "stats" => ui.notice(statistics::summary(&s, &session, rest.parse().ok())?),
                        "mentor" => {
                            return configure_review(s.as_ref(), ui, move || review.clear_mentor())
                                .await
                        }
                        "plugin" => {
                            let integration = s.integrations.clone();
                            let skills = run.context.lock().skills.clone();
                            return PluginMenu {
                                manager: s.plugins.clone().ok_or("No plugin manager")?,
                                skills,
                                settings: s.settings.clone(),
                                ui,
                                reconnect: Arc::new(move || {
                                    integration
                                        .lock()
                                        .reconnect_mcp(None)
                                        .map(|_| ())
                                        .map_err(|e| e.to_string())
                                }),
                            }
                            .interactive(&rest)
                            .await;
                        }
                        "agents" => {
                            agents_interactive(
                                s.presets.clone().ok_or("No agent presets")?,
                                s.tools.as_ref(),
                                s.providers.as_ref(),
                                s.settings.clone(),
                                ui.as_ref(),
                            )
                            .await?
                        }
                        "insights_generate" => {
                            let progress = ui.clone();
                            let report = generate(Arc::new(move |text| {
                                progress.dynamic_line("insights", Some(text.to_owned()))
                            }))
                            .await?;
                            ui.notice(report["report_path"].as_str().unwrap_or_default().into());
                        }
                        _ => return fallback(name, rest).await,
                    }
                    Ok(SlashResult::default())
                })
            })
        };
        let context = CommandContext {
            command_name: action.into(),
            model: s.runtime.model_label(),
            session: session.clone(),
            skills: self.run.context.lock().skills.clone(),
            rest: String::new(),
            sessions: s.sessions.clone(),
            providers: s.providers.clone(),
            pinned: s.pinned.clone(),
            diagnostics: s.diagnostics.clone(),
            settings: s.settings.clone(),
            runtime: s.runtime.clone(),
            ui: ui.clone(),
            actions: command_action,
            settings_action: Some(settings_action),
            menu_action: Some(menu_action.clone()),
        };
        let result = match action {
            "routers" | "tg" | "api" | "agents" | "mentor" | "plugin" | "autoprune"
            | "permissions" | "tools" | "stats" => {
                menu_action(action.into(), String::new()).await?
            }
            "helpers" | "lang" | "statusline" | "ui" | "params" | "prompts" | "lsp" | "mcp" => {
                interactive::settings(&context).await?
            }
            "sandbox" => interactive::sandbox(&context).await?,
            "web" => interactive::web(&context).await?,
            "proxy" => interactive::proxy(&context).await?,
            "models" => interactive::models(&context).await?,
            "skills" => interactive::skills(&context).await?,
            "insights" => interactive::insights(&context).await?,
            "poke" => interactive::poke(&context).await?,
            "compress" => session_actions::compress(&context).await?,
            "reflect" => session_actions::reflect(&context).await?,
            "export" => session_actions::export(&context).await?,
            "copy" => session_actions::copy(&context).await?,
            _ => return Err("Unknown profile action".into()),
        };
        if let Some(mut question) = result.poke_question {
            if question.is_empty() {
                let Some(value) = ui
                    .ask_text(
                        if context.localization().get_lang() == "ru" {
                            "Вопрос"
                        } else {
                            "Question"
                        }
                        .into(),
                        None,
                    )
                    .await
                    .filter(|s| !s.trim().is_empty())
                else {
                    return Ok(json!({}));
                };
                question = value;
            }
            let source = poke_context(&session.lock(), &self.poke.lock())?;
            let (_, answer) =
                create_active_poke_runner(self.run.clone(), c)(question.clone(), source).await?;
            let mut history = self.poke.lock();
            if history.len() >= 5 {
                history.remove(0);
            }
            history.push((question, answer.clone()));
            ui.notice(answer);
        }
        let selected = result.switch_api.is_some();
        if let Some(provider) = result.switch_api {
            let model = result.switch_api_model.unwrap_or_default();
            activate_model(&context, &provider, &model).await?;
        }
        if result.do_compress {
            let source = self.maintenance.recap_source(&mut session.lock())?;
            if source.trim().is_empty() {
                return Err("Session is empty".into());
            }
            let (summary, model) = self
                .maintenance
                .generate_compression(&source, "compress")
                .await?;
            if summary.trim().is_empty() {
                return Err("Empty compression summary".into());
            }
            ui.notice(summary.clone());
            s.sessions
                .compress(
                    self.run.clone(),
                    session,
                    summary.trim(),
                    &model,
                    None,
                    vec![],
                )
                .await?;
            self.clear_session();
        }
        Ok(json!({
            "selected": selected,
            "reflect": result.do_reflect,
            "reload": result.do_compress
        }))
    }
}
