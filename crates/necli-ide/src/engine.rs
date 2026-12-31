use crate::{
    blocking, error,
    events::{self, Dialogue},
    workspace::{Project, Workspace},
    Language, Result, SettingsPort,
};
pub mod commands;
mod turn;
use crate::desktop::Desktop;
use necli_application::{
    agent::{
        interactive_lifecycle::LiveDelivery, interactive_services::recorded_continuation,
        lifecycle_operations::partition_background_results, main_lifecycle::start_working_round,
        requests::AgentRunRequest, subagent_api::MAX_SUBAGENT_CONCURRENCY,
    },
    attachment_context::append_attachment_context,
    frontend::{
        contracts::{AgentRunOptions, FrontendAgentRun},
        runtime::FrontendRuntimeService,
        session_service::FrontendSessionService,
    },
    permissions::policy::ConfiguredPermissionPolicy,
    prompts::runtime_events::format_runtime_event,
    sessions::session::Session,
    tools::service::ToolService,
};
use necli_core::{
    models::{
        agent::{AgentMode, TurnState, UserRequest},
        providers::ProviderCommand,
        telegram::IncomingMessage,
    },
    ports::{
        background::{BackgroundManager, BackgroundProcessControl},
        events::CompositeEventSink,
        frontend_settings::PermissionSettings,
    },
};
use necli_infra::configuration::{
    paths::{BASE_DIR, UI_FILE},
    ui::UiSettingsAdapter,
};
use necli_presentation::{
    commands::{
        menus::{params::EFFORTS, settings::response_format_hint},
        models::{pinned_models, toggle_model_pin},
    },
    file_context::expand_at_references,
    localization,
};
use necli_runtime::{
    composition::{create_runtime_composition, RuntimeComposition},
    integrations::{create_integration_service, RuntimeIntegrationService},
};
use parking_lot::Mutex;
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::{atomic::Ordering, Arc, OnceLock};
use tauri::{ipc::Channel, State};
use turn::{pasted_image, remote_text};

struct Active {
    runtime: Arc<FrontendRuntimeService>,
    dialogue: Arc<Dialogue>,
}

pub struct Engine {
    composition: RuntimeComposition,
    integrations: Arc<RuntimeIntegrationService>,
    active: Mutex<Option<Active>>,
    live: tokio::sync::OnceCell<Desktop>,
    incoming: Mutex<Option<(String, IncomingMessage)>>,
    startup: crate::Startup,
    gate: tokio::sync::Mutex<()>,
}

type Service<'a> = State<'a, Arc<Engine>>;

fn parse_subagent_limit(value: &Value) -> Option<i64> {
    value
        .as_i64()
        .filter(|value| (1..=MAX_SUBAGENT_CONCURRENCY).contains(value))
}

impl Engine {
    pub fn new(startup: crate::Startup, settings: Arc<dyn SettingsPort>) -> Result<Self> {
        let current = Arc::new(OnceLock::new());
        let owner = current.clone();
        let composition = create_runtime_composition(
            Arc::new(UiSettingsAdapter::new(settings, UI_FILE.clone())),
            Arc::new(move |registry| {
                owner
                    .get_or_init(|| create_integration_service(registry))
                    .clone()
            }),
            None,
        );
        composition.lifecycle.initialize_data()?;
        composition
            .lifecycle
            .attach_runtime(composition.container.runtime.clone())?;
        Ok(Self {
            composition,
            integrations: current.get().unwrap().clone(),
            active: Mutex::new(None),
            live: Default::default(),
            incoming: Default::default(),
            startup,
            gate: Default::default(),
        })
    }

    pub async fn close(&self) -> Result<()> {
        if let Some(active) = self.active.lock().as_ref() {
            active.dialogue.stop();
            active.runtime.hard_stop();
        }
        let stop = if let Some(live) = self.live.get() {
            live.tasks.close().await;
            live.review.clear_mentor();
            let bridge = live.telegram.close_bridge().await;
            let run = live.run.close().await;
            bridge.and(run)
        } else {
            Ok(())
        };
        let closed = self.composition.lifecycle.close().await;
        stop.and(closed)
    }

    fn lang(&self) -> Language {
        Language::from_settings(self.composition.settings.as_ref())
    }

    fn dialogue(&self, output: Channel<Value>) -> Arc<Dialogue> {
        let mut dialogue = Dialogue::new(output, self.lang());
        dialogue.permissions = Some(self.composition.permissions.clone());
        Arc::new(dialogue)
    }

    fn tools(&self) -> ToolService {
        ToolService::new(
            self.composition.container.runtime.tool_catalog.clone(),
            self.composition.settings.clone(),
        )
    }

    fn load(&self, project: &Project, id: &str) -> Result<Session> {
        let session = self
            .composition
            .container
            .session_service
            .load(id)?
            .ok_or_else(|| self.lang().tr("Сессия не найдена", "Session not found"))?;
        if session.working_dir != project.dir() {
            return Err(self
                .lang()
                .tr(
                    "Сессия принадлежит другому проекту",
                    "Session belongs to a different project",
                )
                .into());
        }
        Ok(session)
    }

    fn subagent_limit(&self) -> i64 {
        let value = self
            .composition
            .settings
            .get("subagent.max_concurrency", Value::Null);
        parse_subagent_limit(&value).unwrap_or(MAX_SUBAGENT_CONCURRENCY)
    }

    async fn activate_session(&self, live: &Desktop, session: Session) -> Result<()> {
        live.services
            .sessions
            .activate(live.run.as_ref(), Arc::new(Mutex::new(session)))
            .await?;
        live.tasks.close().await;
        self.composition.permissions.reset_session()?;
        if let Some(skills) = &live.run.context.lock().skills {
            skills.reset()
        }
        live.clear_session();
        Ok(())
    }

    async fn interactive(
        &self,
        project: &Project,
        sid: Option<&str>,
        provider: &str,
        model: &str,
        dialogue: Option<Arc<Dialogue>>,
        fresh: bool,
    ) -> Result<&Desktop> {
        let c = &self.composition;
        let label = if provider.is_empty() || model.is_empty() {
            String::new()
        } else {
            c.provider_bundle
                .providers
                .try_get_provider(provider)?
                .filter(|p| p.enabled)
                .and_then(|p| p.models.into_iter().find(|m| m.model_id == model))
                .map(|m| m.display_name)
                .ok_or_else(|| self.lang().tr("Модель недоступна", "Model unavailable"))?
        };
        let first = self.live.get().is_none();
        let live = self
            .live
            .get_or_try_init(|| async {
                let api = (c.make_api_session)(provider, model);
                let run = c.container.create_agent_run(AgentRunOptions {
                    provider_id: provider.into(),
                    model_id: model.into(),
                    display_name: label.clone(),
                    mode: "agent".into(),
                    working_directory: project.dir().into(),
                    api_session: Some(Arc::new(Mutex::new(api))),
                    delivery: Some(Arc::new(LiveDelivery)),
                    continuation: Some(Arc::new(recorded_continuation)),
                    working_round: Some(Arc::new(start_working_round)),
                    background: true,
                    subagent_max_concurrency: self.subagent_limit(),
                    ..Default::default()
                })?;
                Desktop::new(c, run, self.integrations.clone(), project.dir())
            })
            .await?;
        let run = &live.run;
        let switched = fresh
            || run.session().is_none_or(|s| {
                let s = s.lock();
                s.working_dir != project.dir()
                    || match sid {
                        Some(id) => s.id != id,
                        None => !s.messages.is_empty(),
                    }
            });
        if switched {
            let session = match sid {
                Some(id) => self.load(project, id)?,
                None => c.container.session_service.create(project.dir())?,
            };
            self.activate_session(live, session).await?;
        }
        if first {
            necli_telegram_bridge::frontend::start_bridge(&live.telegram).await;
        }
        let current = run.model();
        if !provider.is_empty()
            && !model.is_empty()
            && (current.provider_id != provider || current.model_id != model)
        {
            live.services
                .runtime
                .activate_model(provider, model, &label)
                .await?;
        }
        if let Some(dialogue) = dialogue {
            let permissions = c.permissions.clone();
            *run.interaction_port.write() = Some(dialogue.clone());
            let mut ctx = run.context.lock();
            ctx.permission_policy = Some(Arc::new(ConfiguredPermissionPolicy {
                decision_lookup: Arc::new(move |name| permissions.get_decision(name)),
                confirmation_policy: dialogue,
            }));
            ctx.subagent_max_concurrency = self.subagent_limit();
        }
        Ok(live)
    }

    fn catalogue(&self) -> Result<Value> {
        let c = &self.composition;
        let providers = c
            .provider_bundle
            .providers
            .list_providers()
            .into_iter()
            .filter(|p| p.enabled)
            .map(|p| {
                json!({
                    "id":p.descriptor.id, "name":p.descriptor.name,
                    "models":p.models, "defaultModel":p.default_model,
                    "balance":c.provider_bundle.providers.usage(&p.descriptor.id).values.get("balance")
                })
            })
            .collect::<Vec<_>>();
        let templates = c
            .provider_bundle
            .providers
            .templates()
            .iter()
            .filter(|t| t.capabilities.auth_kind != "oauth")
            .map(|t| json!({"id":t.id,"name":t.name,"base":t.base_url}))
            .collect::<Vec<_>>();
        Ok(json!({
            "display": {
                "minimal": c.settings.get("display_minimal", false.into()),
                "blocks": necli_infra::configuration::display::get_full_blocks(c.settings.as_ref(), true),
                "diff": c.settings.get("diff.mode", necli_core::ports::frontend_settings::DEFAULT_DIFF_MODE.into())
            },
            "colors": c.settings.get("colors", json!({})),
            "variant": c.settings.get("variant", "dark".into()),
            "updates": c.settings.get("update_check_enabled", true.into()),
            "version": env!("CARGO_PKG_VERSION"),
            "language": localization::Localization::new(c.settings.as_ref()).get_lang(),
            "statusline": c.settings.get("statusline", json!({})),
            "providers": providers,
            "pinnedModels": pinned_models(c.settings.as_ref()),
            "templates": templates,
            "provider":c.settings.get("active_api", "".into()),
            "model":c.settings.get("active_api_model","".into()),
            "profile":BASE_DIR.to_string_lossy(),
            "telegram":c.settings.get("telegram_enabled",false.into()),
            "startup": self.startup,
            "connected": self.live.get().is_some_and(|live| live.telegram.bridge.is_running()),
            "dictation":c.settings.get("groq_transcription_api_key",Value::Null).as_str().is_some_and(|s|!s.trim().is_empty()),
            "silent":c.settings.get("telegram_silent_mode",false.into()),
            "silentTools":c.settings.get("telegram_silent_tool_dump",true.into()),
            "efforts":EFFORTS,
            "effort":c.settings.get("reasoning_effort", "".into()),
            "subagentLimit":self.subagent_limit(),
            "maxSubagents":MAX_SUBAGENT_CONCURRENCY
        }))
    }

    async fn execute(
        &self,
        run: &dyn FrontendAgentRun,
        events: &Arc<Dialogue>,
        mut next: AgentRunRequest,
    ) -> Result<Value> {
        let background = &self.composition.background;
        let context = run.context();
        let live = self
            .live
            .get()
            .ok_or_else(|| self.lang().tr("Нет активного хода", "No active turn"))?;
        loop {
            if events.stopped.load(Ordering::Acquire) {
                return Ok(json!({"state":"INTERRUPTED"}));
            }
            if live.telegram.bridge.is_running() {
                next.event_sink = Some(Arc::new(CompositeEventSink::new(vec![
                    events.clone(),
                    live.telegram.presenter.clone(),
                ])));
                next.file_delivery = Some(Arc::new(live.telegram.bridge.clone()));
            } else {
                next.event_sink = Some(events.clone());
            }
            next.response_format_hint = response_format_hint(self.composition.settings.as_ref());
            let result = run.execute(next).await.map_err(error)?;
            if result.state != TurnState::WaitingBackground {
                return Ok(
                    json!({"state":result.state.name(),"text":result.text,"usage":result.usage}),
                );
            }
            let (tx, mut rx) = tokio::sync::oneshot::channel();
            *events.supplement.lock() = Some(tx);
            events.send(json!({"kind":"status","text":events.lang.tr("Ожидание фоновых задач","Waiting for background tasks"),"waiting":true}))?;
            let ready = background.get_finish_event().ok_or(events.lang.tr(
                "Нет обработчика фоновых событий",
                "Background event handler unavailable",
            ))?;
            loop {
                if events.stopped.load(Ordering::Acquire) {
                    return Ok(json!({"state":"INTERRUPTED"}));
                }
                ready.clear();
                if !context.lock().has_running_subagents()
                    && (background.has_pending_finished() || !background.running())
                {
                    break;
                }
                tokio::select! { _=ready.wait()=>{}, _=events.wake.notified()=>{} }
                if events.supplement.lock().is_none() {
                    break;
                }
            }
            events.supplement.lock().take();
            if events.stopped.load(Ordering::Acquire) {
                return Ok(json!({"state":"INTERRUPTED"}));
            }
            events.send(json!({"kind":"status","text":events.lang.tr("Продолжение работы","Resuming work"),"waiting":false}))?;
            if let Ok(text) = rx.try_recv() {
                run.session()
                    .ok_or(events.lang.tr("Нет сессии", "No session"))?
                    .lock()
                    .add_user_message(&text, &run.model().display_name, None)?;
                next = AgentRunRequest {
                    request: UserRequest {
                        text,
                        images: vec![],
                    },
                    is_continuation: true,
                    ..Default::default()
                };
                continue;
            }
            let (notice, notifications) =
                partition_background_results(background.drain(), &mut context.lock())?;
            if notice.is_empty() && notifications.is_empty() {
                return Ok(json!({"state":"COMPLETED","text":result.text}));
            }
            next = AgentRunRequest {
                is_continuation: true,
                background_resume: true,
                user_initiated: false,
                background_notifications: Some(notifications),
                runtime_events: if notice.is_empty() {
                    vec![]
                } else {
                    vec![notice]
                },
                ..Default::default()
            };
        }
    }
}

#[tauri::command]
pub async fn models(engine: Service<'_>) -> Result<Value> {
    let engine = engine.inner().clone();
    blocking(move || engine.catalogue()).await
}

#[tauri::command]
pub async fn add_provider(
    engine: Service<'_>,
    name: String,
    template: String,
    base: String,
    key: String,
    model: String,
) -> Result<String> {
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine
            .lang()
            .tr("Дождитесь завершения хода", "Wait for the turn to finish")
    })?;
    if name.trim().is_empty()
        || model.trim().is_empty()
        || !(base.starts_with("https://") || base.starts_with("http://"))
    {
        return Err(engine
            .lang()
            .tr(
                "Проверьте имя, адрес API и модель",
                "Check the name, API URL and model",
            )
            .into());
    }
    let providers = engine.composition.provider_bundle.providers.clone();
    blocking(move || {
        let view = providers.create_custom_provider(
            name.trim(),
            &template,
            base.trim(),
            Some(key.trim()),
        )?;
        let id = view.descriptor.id;
        if !view.models.iter().any(|m| m.model_id == model.trim()) {
            providers.execute(ProviderCommand {
                provider_id: id.clone(),
                action: "model_add".into(),
                values: json!({"model_id":model.trim(),"display_name":model.trim()})
                    .as_object()
                    .unwrap()
                    .clone(),
            })?;
        }
        Ok(id)
    })
    .await
}

#[tauri::command]
pub async fn sessions(
    engine: Service<'_>,
    project: Workspace<'_>,
    all: Option<bool>,
) -> Result<Value> {
    let service = engine.composition.container.session_service.clone();
    let root = project.dir().to_owned();
    blocking(move || {
        let mut list = service.list_sessions(0, true)?;
        if !all.unwrap_or(false) {
            list.retain(|s| s.get("working_dir").and_then(Value::as_str) == Some(&root));
        }
        let pinned = necli_infra::configuration::frontend::PinnedSessionsAdapter.get_pinned();
        for entry in &mut list {
            let pin = entry
                .get("id")
                .and_then(Value::as_str)
                .is_some_and(|id| pinned.contains(id));
            entry.insert("pinned".into(), pin.into());
        }
        list.sort_by_key(|s| s["pinned"] != true);
        Ok(json!(list))
    })
    .await
}

#[tauri::command]
pub async fn session_action(
    engine: Service<'_>,
    project: Workspace<'_>,
    id: String,
    action: String,
    title: Option<String>,
) -> Result<()> {
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine
            .lang()
            .tr("Дождитесь завершения хода", "Wait for the turn to finish")
    })?;
    let store = &engine.composition.container.session_service;
    let pinned = necli_infra::configuration::frontend::PinnedSessionsAdapter;
    let mut saved = store
        .load(&id)?
        .ok_or_else(|| engine.lang().tr("Сессия не найдена", "Session not found"))?;
    if action == "open" {
        let root = Project::new(
            std::path::Path::new(&saved.working_dir),
            engine.composition.settings.clone(),
        )?;
        std::process::Command::new(std::env::current_exe().map_err(error)?)
            .args([root.dir(), "--resume", &id])
            .spawn()
            .map_err(error)?;
        return Ok(());
    }
    if action == "pin" {
        pinned.toggle(&id)?;
        return Ok(());
    }
    if saved.working_dir != project.dir() {
        return Err(engine
            .lang()
            .tr(
                "Сессия принадлежит другому проекту",
                "Session belongs to a different project",
            )
            .into());
    }
    let active = engine
        .live
        .get()
        .and_then(|l| l.run.session())
        .filter(|s| s.lock().id == id);
    match action.as_str() {
        "rename" => {
            let name = title
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| engine.lang().tr("Введите название", "Enter a name"))?;
            saved.title = name.into();
            store.save(&mut saved)?;
            if let Some(active) = active {
                active.lock().title = name.into();
            }
        }
        "delete" => {
            if active.is_some() {
                engine
                    .activate_session(engine.live.get().unwrap(), store.create(project.dir())?)
                    .await?;
            }
            store.delete(&id)?;
            if pinned.get_pinned().contains(&id) {
                pinned.toggle(&id)?;
            }
        }
        _ => {
            return Err(engine
                .lang()
                .tr("Неизвестное действие с сессией", "Unknown session action")
                .into())
        }
    }
    Ok(())
}

#[tauri::command]
pub async fn history(
    engine: Service<'_>,
    project: Workspace<'_>,
    id: String,
    branch: bool,
) -> Result<Value> {
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine.lang().tr(
            "Сначала остановите активный ход",
            "Stop the active turn first",
        )
    })?;
    let project = project.inner().clone();
    let service = engine.inner().clone();
    blocking(move || {
        let s = service.load(&project, &id)?;
        let messages = events::transcript(&s, service.lang())?;
        let mut summary = s.summary()?;
        if branch {
            if s.messages.is_empty() {
                return Err(service
                    .lang()
                    .tr("В сессии нет сообщений", "Session has no messages")
                    .into());
            }
            let sessions = FrontendSessionService::new(
                service.composition.container.session_service.clone(),
                None,
            );
            summary = sessions.prepare_branch(&s)?.lock().summary()?;
        }
        let plan = if branch {
            None
        } else {
            necli_runtime::planning::create_plan_service(
                service
                    .composition
                    .container
                    .session_service
                    .location(&s, false)?,
            )
            .load()?
            .filter(|p| !p.is_complete())
        };
        Ok(json!({"summary":summary,"messages":messages,"plan":plan}))
    })
    .await
}

#[tauri::command]
pub async fn archived_run(
    engine: Service<'_>,
    project: Workspace<'_>,
    id: String,
    run: String,
) -> Result<Vec<Value>> {
    let service = engine.inner().clone();
    let project = project.inner().clone();
    blocking(move || events::archived_run(&service.load(&project, &id)?, &run, service.lang()))
        .await
}

#[tauri::command]
pub fn cancel_job(engine: Service, id: String) -> bool {
    let jobs = &engine.composition.background;
    jobs.snapshot_job_state(&id)
        .is_some_and(|job| job.visible && job.status == "running")
        && jobs.cancel_background(&id)
}

#[tauri::command]
pub fn job_output(engine: Service, id: String) -> Option<String> {
    let jobs = &engine.composition.background;
    jobs.snapshot_job_state(&id)
        .filter(|job| job.visible && job.status == "running")
        .map(|_| jobs.snapshot_job_output(&id, Some(events::PREVIEW_CHARS as i64)))
}

#[tauri::command]
pub async fn worker_file(
    engine: Service<'_>,
    project: Workspace<'_>,
    run: String,
    index: i64,
    path: String,
) -> Result<Value> {
    project.require_trust()?;
    let root = engine
        .active
        .lock()
        .as_ref()
        .ok_or_else(|| engine.lang().tr("Ход завершён", "Turn has ended"))?
        .dialogue
        .worktree(run, index)?;
    let project = project.inner().clone();
    blocking(move || project.read_worktree(&root, &path)).await
}

#[tauri::command]
pub async fn integrations(
    engine: Service<'_>,
    project: Workspace<'_>,
    start: bool,
) -> Result<Value> {
    if start {
        project.require_trust()?;
        engine.composition.lifecycle.start(false).await?;
    }
    let engine = engine.inner().clone();
    blocking(move || {
        let service = engine.integrations.lock();
        let catalog = engine.tools();
        let mut tools = catalog.list_tools(false);
        for entry in &mut tools {
            let name = entry["name"].as_str().unwrap_or_default();
            let rule = engine.composition.permissions.get_decision(name);
            let key = format!("tools.description.{name}");
            let description = localization::Localization::new(engine.composition.settings.as_ref())
                .t(&key, &Default::default())?;
            let scope = engine.composition.permissions.get_scope(name);
            let fixed = catalog
                .catalog
                .get(name)
                .is_some_and(|d| d.policy.always_enabled);
            let required = catalog.catalog.requires_permission(name);
            entry.insert("fixed".into(), fixed.into());
            entry.insert("required".into(), required.into());
            entry.insert("scope".into(), json!(scope));
            if description != key {
                entry.insert("description".into(), description.into());
            }
            entry.insert("rule".into(), rule.into());
        }
        let mcp = service
            .mcp_status()?
            .iter()
            .map(|s| json!({"id":s.get("id"),"status":s.get("status")}))
            .collect::<Vec<_>>();
        let lsp = service
            .lsp_configs()?
            .iter()
            .map(|s| json!({"id":s.get("id"),"enabled":s.get("enabled")}))
            .collect::<Vec<_>>();
        Ok(json!({"tools":tools,"mcp":mcp,"lsp":lsp}))
    })
    .await
}

#[tauri::command]
pub fn configure(engine: Service, name: String, value: Value, scope: Option<String>) -> Result<()> {
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine
            .lang()
            .tr("Дождитесь завершения хода", "Wait for the turn to finish")
    })?;
    match name.as_str() {
        "model_pin" => {
            let (provider, model): (String, String) =
                serde_json::from_value(value).map_err(error)?;
            let c = &engine.composition;
            if !c
                .provider_bundle
                .providers
                .try_get_provider(&provider)?
                .is_some_and(|p| p.enabled && p.models.iter().any(|m| m.model_id == model))
            {
                return Err(engine
                    .lang()
                    .tr("Модель недоступна", "Model unavailable")
                    .into());
            }
            toggle_model_pin(c.settings.as_ref(), (provider, model))?;
            return Ok(());
        }
        "language" | "diff.mode" | "reasoning_effort" => {
            let choices: &[&str] = match name.as_str() {
                "language" => localization::SUPPORTED_LANGS,
                "diff.mode" => &["inline", "side_by_side"],
                _ => EFFORTS,
            };
            if !value.as_str().is_some_and(|s| choices.contains(&s)) {
                return Err(engine
                    .lang()
                    .tr("Неизвестное значение настройки", "Unknown setting value")
                    .into());
            }
            return engine.composition.settings.set_value(&name, value);
        }
        "telegram_silent_mode"
        | "telegram_silent_tool_dump"
        | "update_check_enabled"
        | "display_minimal" => {
            return engine.composition.settings.set_value(
                &name,
                value
                    .as_bool()
                    .ok_or_else(|| {
                        engine
                            .lang()
                            .tr("Ожидается переключатель", "Expected a boolean value")
                    })?
                    .into(),
            );
        }
        "subagent.max_concurrency" => {
            let limit = parse_subagent_limit(&value).ok_or_else(|| {
                format!(
                    "{} {MAX_SUBAGENT_CONCURRENCY}",
                    engine
                        .lang()
                        .tr("Укажите целое число от 1 до", "Enter an integer from 1 to")
                )
            })?;
            return engine.composition.settings.set_value(&name, limit.into());
        }
        _ => {}
    }
    let tools = engine.tools();
    let descriptor = tools
        .catalog
        .get(&name)
        .ok_or_else(|| engine.lang().tr("Неизвестный инструмент", "Unknown tool"))?;
    if let Some(enabled) = value.as_bool() {
        if descriptor.policy.always_enabled {
            return Err(engine
                .lang()
                .tr("Инструмент всегда включён", "Tool is always enabled")
                .into());
        }
        return tools.set_enabled(&name, enabled);
    }
    if !tools.catalog.requires_permission(&name) {
        return Err(engine
            .lang()
            .tr(
                "Инструмент не запрашивает разрешение",
                "Tool does not request permission",
            )
            .into());
    }
    let rule = value
        .as_str()
        .ok_or_else(|| engine.lang().tr("Неизвестное правило", "Unknown rule"))?;
    if rule == "ask" {
        engine.composition.permissions.reset_tool(&name)
    } else {
        engine.composition.permissions.set_decision(
            &name,
            rule,
            scope.as_deref().unwrap_or("process"),
        )
    }
}

#[derive(Deserialize, serde::Serialize)]
struct Position {
    line: u32,
    character: u32,
}

#[derive(Deserialize, serde::Serialize)]
struct Range {
    start: Position,
    end: Position,
}

#[derive(Deserialize, serde::Serialize)]
pub struct Diagnostic {
    range: Range,
    severity: Option<u32>,
    message: String,
    source: Option<String>,
    code: Option<Value>,
}

#[tauri::command]
pub async fn diagnostics(
    project: Workspace<'_>,
    path: String,
    version: String,
) -> Result<Vec<Diagnostic>> {
    project.require_trust()?;
    let target = project.resolve(&path)?;
    let lang = project.lang();
    blocking(move || {
        use necli_tools::tools::lsp_client::{init_lsp_from_config, LSPManager};
        let manager = LSPManager::new();
        init_lsp_from_config(&manager, &necli_infra::configuration::lsp::list_servers());
        let result = match manager._ensure_server(&target) {
            Some(server) => manager.diagnostics(&server, &target),
            None => Err(match lang {
                Language::Russian => format!("Не удалось запустить языковой сервер для {path}. Проверьте установку и раздел «MCP и LSP» в настройках"),
                Language::English => format!("Could not start the language server for {path}. Check the installation and the MCP and LSP settings"),
            }),
        };
        manager.shutdown();
        let issues = result?;
        if crate::workspace::hash(&std::fs::read(target).map_err(error)?) != version {
            return Err(lang.tr("Файл изменился, повторите диагностику","File changed. Run diagnostics again").into());
        }
        issues
            .into_iter()
            .map(|issue| serde_json::from_value(issue).map_err(error))
            .collect()
    })
    .await
}

#[derive(Deserialize)]
pub struct Submission {
    session: Option<String>,
    provider: String,
    model: String,
    mode: AgentMode,
    text: String,
    images: Vec<(String, String)>,
    source: Option<String>,
    remote: Option<String>,
    #[serde(default)]
    reflect: bool,
}

#[tauri::command]
pub async fn submit(
    engine: Service<'_>,
    project: Workspace<'_>,
    mut request: Submission,
    output: Channel<Value>,
    window: tauri::Window,
) -> Result<Value> {
    project.require_trust()?;
    let lang = engine.lang();
    let _idle = engine
        .gate
        .try_lock()
        .map_err(|_| lang.tr("Уже есть активный ход", "A turn is already running"))?;
    let started = std::time::Instant::now();
    if request.provider.is_empty() || request.model.is_empty() {
        return Err(lang.tr("Выберите модель", "Select a model").into());
    }
    let remote = if let Some(token) = &request.remote {
        let live = engine
            .live
            .get()
            .filter(|live| live.telegram.bridge.is_running())
            .ok_or(lang.tr("Telegram отключён", "Telegram is disconnected"))?;
        let current = live
            .run
            .session()
            .ok_or(lang.tr("Нет активной сессии", "No active session"))?;
        let current = current.lock();
        if current.working_dir != project.dir()
            || request.session.as_ref() != (!current.messages.is_empty()).then_some(&current.id)
        {
            return Err(lang
                .tr("Сессия Telegram изменилась", "Telegram session changed")
                .into());
        }
        let mut pending = engine.incoming.lock();
        if !pending.as_ref().is_some_and(|(id, _)| id == token) {
            return Err(lang
                .tr(
                    "Сообщение Telegram уже обработано",
                    "Telegram message already processed",
                )
                .into());
        }
        let (_, msg) = pending.take().unwrap();
        request.text = remote_text(&msg);
        request.images.clear();
        request.source = None;
        request.reflect = false;
        Some(msg)
    } else {
        None
    };
    if request.text.trim().is_empty() {
        return Err(lang.tr("Введите запрос", "Enter a request").into());
    }
    let c = &engine.composition;
    let service = &c.container.session_service;
    let dialogue = engine.dialogue(output);
    let live = engine
        .interactive(
            &project,
            request.session.as_deref(),
            &request.provider,
            &request.model,
            Some(dialogue.clone()),
            false,
        )
        .await?;
    let run = &live.run;
    let model = run.model();
    let session = run
        .session()
        .ok_or(lang.tr("Нет активной сессии", "No active session"))?;
    let is_continuation = session.lock().message_count() > 0;
    if !is_continuation {
        service.rename(&mut session.lock(), &request.text)?;
    }
    let mut images = request
        .images
        .iter()
        .map(|(name, version)| {
            if let Some(data) = version.strip_prefix("data:image/") {
                return pasted_image(&service.location(&session.lock(), true)?, data, lang);
            }
            let path = project.resolve(name)?;
            if std::fs::metadata(&path).map_err(error)?.len() > 32 * 1024 * 1024
                || crate::workspace::hash(&std::fs::read(&path).map_err(error)?) != *version
            {
                return Err(match lang {
                    Language::Russian => {
                        format!("Изображение {name} изменилось. Приложите его заново")
                    }
                    Language::English => format!("Image {name} changed. Attach it again"),
                });
            }
            Ok(path)
        })
        .collect::<Result<Vec<_>>>()?;
    if remote.is_some() {
        let (poll, permission) = live.telegram.interactions();
        *run.interaction_port.write() = Some(poll);
        run.context.lock().permission_policy = Some(permission);
    }
    let runtime = live.services.runtime.clone();
    runtime.set_mode(&request.mode.to_string())?;
    *engine.active.lock() = Some(Active {
        runtime,
        dialogue: dialogue.clone(),
    });
    let result = async {
        c.lifecycle.start(false).await?;
        let root = project.inner().clone();
        let before = blocking(move || Ok(root.capture(true))).await?;
        let mut references: Vec<Value> = images
            .iter()
            .map(|path| {
                json!({
                    "path":path, "is_image":true,
                    "name":path.file_name().unwrap_or_default().to_string_lossy()
                })
            })
            .collect();
        if let Some(msg) = &remote {
            references.extend(
                msg.attachments
                    .iter()
                    .map(|file| Value::Object(file.to_history())),
            );
            images.extend(
                msg.attachments
                    .iter()
                    .filter(|file| file.is_image)
                    .map(|file| file.path.clone()),
            );
        }
        let mut text = if request.reflect {
            format_runtime_event(
                "reflect_task",
                necli_resources::prompts::session::REFLECT_PROMPT,
            )?
        } else {
            append_attachment_context(&request.text, &references)?
        };
        if let Some(source) = request
            .source
            .filter(|s| s.contains('@') && request.text.starts_with(s))
        {
            let root = run.working_directory();
            let diagnostics = live.services.diagnostics.clone();
            let (_, context, refs) =
                blocking(move || Ok(expand_at_references(&source, &root, diagnostics.as_ref())))
                    .await?;
            for reason in refs.into_iter().filter_map(|r| r.error) {
                dialogue.send(json!({"kind":"notice","text":reason}))?;
            }
            if !context.is_empty() {
                text = format!("{context}\n\n{text}")
            }
        }
        let helper = if request.reflect {
            let permission = run
                .context
                .lock()
                .permission_policy
                .clone()
                .ok_or(lang.tr("Нет политики разрешений", "No permission policy"))?;
            necli_runtime::interactive::bind_reflect_helper(
                c.routes.clone(),
                Some(c.make_api_session.clone()),
                live.services.create_agent_run.clone(),
                permission,
                dialogue.clone(),
                c.settings.clone(),
            )(run.as_ref(), session.clone())?
        } else {
            None
        };
        if let Some(helper) = &helper {
            if let Some(active) = engine.active.lock().as_mut() {
                active.runtime = Arc::new(FrontendRuntimeService::new(
                    helper.clone(),
                    None,
                    None,
                    None,
                ))
            }
        }
        let message = {
            let mut s = session.lock();
            let msg = if request.reflect {
                s.add_runtime_event(&text, &model.display_name)?
            } else {
                s.add_user_message(&request.text, &model.display_name, Some(references))?
            };
            dialogue.send(json!({"kind":"session","id":s.id,"title":s.title}))?;
            msg
        };
        let bridge = &live.telegram.bridge;
        let connected = bridge.is_running();
        let next = AgentRunRequest {
            request: UserRequest { text, images },
            is_continuation: is_continuation || request.reflect,
            ..Default::default()
        };
        let result = async {
            if connected {
                if remote.is_some() {
                    bridge.begin_turn()?
                } else {
                    bridge.begin_terminal_turn(&session, &request.text).await?
                }
                bridge
                    .begin_user_task(&request.text, session.clone(), &message.id, run.model())
                    .await?;
            }
            let number = session
                .lock()
                .messages
                .iter()
                .filter(|m| m.role == "user")
                .count() as i64;
            if !request.reflect {
                live.tasks.maybe_launch_recap(
                    run.as_ref(),
                    &live.maintenance,
                    number,
                    live.services.diagnostics.clone(),
                )
            }
            let selected = helper.as_deref().unwrap_or(run.as_ref());
            let mut result = engine.execute(selected, &dialogue, next).await?;
            if !request.reflect && result["state"] == "COMPLETED" {
                if let Err(reason) = engine
                    .inner()
                    .review(&request.text, dialogue.clone(), &mut result)
                    .await
                {
                    dialogue.send(json!({"kind":"notice","text":reason}))?;
                }
            }
            if result["state"] == "COMPLETED" && !dialogue.stopped.load(Ordering::Acquire) {
                if let Err(reason) = live.maintain(dialogue.clone()).await {
                    dialogue.send(json!({"kind":"notice","text":reason}))?;
                }
            }
            Ok::<_, String>(result)
        }
        .await;
        if connected {
            bridge.end_turn(false).await;
        }
        if let Some(helper) = helper {
            helper.close().await?;
            live.services
                .sessions
                .activate(run.as_ref(), session.clone())
                .await?;
        }
        live.notifications.notify_turn_finished(
            Some(started.elapsed().as_secs_f64()),
            window.is_focused().unwrap_or(true),
            std::time::Instant::now(),
            dialogue.stopped.load(Ordering::Acquire),
            false,
        );
        let root = project.inner().clone();
        let (changes, version, complete) = blocking(move || {
            let after = root.capture(true);
            Ok((
                before.changes(&after),
                after.version(),
                before.complete && after.complete,
            ))
        })
        .await?;
        let mut s = session.lock();
        service.save(&mut s)?;
        let turn = match result {
            Ok(value) => value,
            Err(e) => json!({"state":"FAILED","text":e}),
        };
        Ok(json!({
            "summary":s.summary()?, "turn":turn, "changes":changes,
            "version":version, "complete":complete
        }))
    }
    .await;
    dialogue.stop();
    engine.active.lock().take();
    result
}

#[tauri::command]
pub fn supplement(engine: Service, text: String) -> Result<bool> {
    if text.trim().is_empty() {
        return Err(engine.lang().tr("Введите запрос", "Enter a request").into());
    }
    let active = engine.active.lock();
    let Some(active) = active.as_ref() else {
        return Ok(false);
    };
    let mut slot = active.dialogue.supplement.lock();
    let Some(tx) = slot.take() else {
        return Ok(false);
    };
    let accepted = tx.send(text).is_ok();
    active.dialogue.wake.notify_one();
    Ok(accepted)
}

#[tauri::command]
pub async fn activate(
    engine: Service<'_>,
    project: Workspace<'_>,
    session: Option<String>,
    provider: String,
    model: String,
) -> Result<bool> {
    project.require_trust()?;
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine
            .lang()
            .tr("Дождитесь завершения хода", "Wait for the turn to finish")
    })?;
    let live = engine
        .interactive(
            &project,
            session.as_deref(),
            &provider,
            &model,
            None,
            session.is_none(),
        )
        .await?;
    Ok(live.telegram.bridge.is_running())
}

#[tauri::command]
pub async fn telegram_inbox(engine: Service<'_>, project: Workspace<'_>) -> Result<Value> {
    project.require_trust()?;
    let Some(live) = engine.live.get() else {
        return Ok(Value::Null);
    };
    if !live.telegram.bridge.is_running() {
        return Ok(json!({"connected":false}));
    }
    let Ok(_idle) = engine.gate.try_lock() else {
        return Ok(Value::Null);
    };
    if live
        .run
        .session()
        .is_none_or(|s| s.lock().working_dir != project.dir())
    {
        return Err(engine
            .lang()
            .tr(
                "Сессия Telegram принадлежит другому проекту",
                "Telegram session belongs to a different project",
            )
            .into());
    }
    let mut pending = engine.incoming.lock();
    if pending.is_none() {
        *pending = live
            .telegram
            .bridge
            .incoming_queue()
            .and_then(|q| q.get_nowait())
            .map(|msg| (uuid::Uuid::new_v4().to_string(), msg));
    }
    let model = live.run.model();
    let session = live.run.session().and_then(|s| {
        let s = s.lock();
        (!s.messages.is_empty()).then(|| s.id.clone())
    });
    Ok(json!({
        "connected": true,
        "session": session,
        "provider": model.provider_id,
        "model": model.model_id,
        "mode": live.services.runtime.mode(),
        "message": pending.as_ref().map(|(id, msg)| json!({"id": id, "text": remote_text(msg)}))
    }))
}

#[tauri::command]
pub async fn transcribe(
    engine: Service<'_>,
    project: Workspace<'_>,
    audio: Vec<u8>,
    format: String,
) -> Result<String> {
    project.require_trust()?;
    if !matches!(format.as_str(), "ogg" | "webm" | "mp4" | "wav")
        || audio.is_empty()
        || audio.len() > 25 * 1024 * 1024
    {
        return Err(engine
            .lang()
            .tr(
                "Проверьте формат записи и размер (до 25 МБ)",
                "Check the recording format and size (up to 25 MB)",
            )
            .into());
    }
    let settings = &engine.composition.settings;
    let key = settings.get("groq_transcription_api_key", Value::Null);
    let key = key
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| {
            engine.lang().tr(
                "Настройте ключ Groq для диктовки",
                "Set up a Groq API key for dictation",
            )
        })?;
    necli_providers::groq_transcription::transcribe_audio(
        settings.as_ref(),
        key,
        &format!("dictation.{format}"),
        &audio,
    )
    .await
}

#[tauri::command]
pub fn respond(engine: Service, id: String, answer: Value) -> Result<()> {
    engine
        .active
        .lock()
        .as_ref()
        .ok_or_else(|| engine.lang().tr("Нет активного хода", "No active turn"))?
        .dialogue
        .answer(&id, answer)
}

#[tauri::command]
pub fn stop(engine: Service, force: bool) -> Result<()> {
    if let Some(live) = engine.live.get() {
        live.review.clear_mentor();
        live.tasks.cancel_compression();
    }
    let active = engine.active.lock();
    let active = active
        .as_ref()
        .ok_or_else(|| engine.lang().tr("Нет активного хода", "No active turn"))?;
    active.dialogue.stop();
    if force {
        active.runtime.hard_stop();
    } else {
        active.runtime.soft_stop();
    }
    Ok(())
}

#[tauri::command]
pub fn cancel_worker(engine: Service, run: String, index: i64) -> Result<bool> {
    engine
        .active
        .lock()
        .as_ref()
        .ok_or_else(|| engine.lang().tr("Нет активного хода", "No active turn"))?
        .dialogue
        .cancel_worker(run, index)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn startup_resolves_workdir_and_requires_complete_overrides() {
        let (root, options) = crate::parse_startup(
            [
                "-w",
                "work tree",
                "--model=chosen",
                "-A",
                "local",
                "--resume",
                "session-id",
            ]
            .map(str::to_owned),
            Language::English,
        )
        .unwrap();
        assert_eq!(root, std::path::PathBuf::from("work tree"));
        assert_eq!(
            json!(options),
            json!({"api":"local","model":"chosen","resume":"session-id"})
        );
        for invalid in [
            vec!["--model"],
            vec!["--resume", "--api"],
            vec!["a", "b"],
            vec!["--api="],
        ] {
            assert!(
                crate::parse_startup(invalid.into_iter().map(str::to_owned), Language::English)
                    .is_err()
            )
        }
    }

    #[test]
    fn pasted_images_are_scoped_to_the_session_and_validated_before_writing() {
        let folder = tempfile::tempdir().unwrap();
        for invalid in [
            "svg+xml;base64,YQ==",
            "png;base64,YQ==",
            "jpeg;base64,???",
            "png",
        ] {
            assert!(pasted_image(folder.path(), invalid, Language::Russian).is_err());
        }
        assert_eq!(folder.path().read_dir().unwrap().count(), 0);
        let png = "png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        assert_eq!(
            pasted_image(folder.path(), "png", Language::English),
            Err("Invalid image".into())
        );
        assert_eq!(
            pasted_image(folder.path(), "png", Language::Russian),
            Err("Некорректное изображение".into())
        );
        let path = pasted_image(folder.path(), png, Language::English).unwrap();
        assert_eq!(
            path.parent(),
            Some(folder.path().join("clipboard_images").as_path())
        );
        assert_eq!(&std::fs::read(path).unwrap()[..8], b"\x89PNG\r\n\x1a\n");
    }

    #[test]
    fn subagent_limit_accepts_only_integers_in_the_runtime_range() {
        for limit in [1, 4, MAX_SUBAGENT_CONCURRENCY] {
            assert_eq!(parse_subagent_limit(&json!(limit)), Some(limit));
        }
        for value in [
            Value::Null,
            json!(false),
            json!("4"),
            json!(1.5),
            json!(-1),
            json!(0),
            json!(MAX_SUBAGENT_CONCURRENCY + 1),
        ] {
            assert_eq!(parse_subagent_limit(&value), None, "{value}");
        }
    }
}
