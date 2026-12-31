use crate::{
    application::{
        agent::{
            interactive_lifecycle::LiveDelivery, interactive_services::recorded_continuation,
            main_lifecycle::start_working_round, subagent_api::MAX_SUBAGENT_CONCURRENCY,
        },
        frontend::contracts::{api_session, AgentRunFactory, AgentRunOptions, FrontendAgentRun},
        history_mapper::restore_api_session_history,
        model_routes::ModelRouteResolver,
        sessions::service::SharedSession,
    },
    composition::{ApiSessionFactory, RuntimeComposition},
    core::{
        models::mode::AgentMode,
        ports::{
            cancellation::CancellationSource,
            events::{EventSink, NullEventSink},
            interaction::UserInteractionPort,
            permission::PermissionPolicy,
            settings::SettingsPort,
        },
    },
    infrastructure::tools::{
        catalog::RegistryToolCatalog,
        executor::{RegistryToolExecutor, WorkingDirectoryContext},
        runtime::catalog::ToolHandler,
        shell::ShellTool,
    },
};
use parking_lot::Mutex;
use std::sync::Arc;

pub type ReflectRunFactory = Arc<
    dyn Fn(
            &dyn FrontendAgentRun,
            SharedSession,
        ) -> Result<Option<Arc<dyn FrontendAgentRun>>, String>
        + Send
        + Sync,
>;

pub fn bind_reflect_helper(
    routes: Arc<ModelRouteResolver>,
    api: Option<ApiSessionFactory>,
    factory: AgentRunFactory,
    permission: Arc<dyn PermissionPolicy>,
    interaction: Arc<dyn UserInteractionPort>,
    settings: Arc<dyn SettingsPort>,
) -> ReflectRunFactory {
    Arc::new(move |main, session| {
        if !routes.action_uses_helper("reflect") {
            return Ok(None);
        }
        let api = api
            .as_ref()
            .ok_or("Model session factory is not composed for /reflect")?;
        let model = main.model();
        let route = routes.effective_action_route("reflect", &model.provider_id, &model.model_id);
        let helper = Arc::new(Mutex::new(api(&route.provider_id, &route.model_id)));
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

pub type PokeRunner = Arc<
    dyn Fn(String, String) -> futures::future::BoxFuture<'static, Result<(String, String), String>>
        + Send
        + Sync,
>;
tokio::task_local! {
    pub static POKE_EVENTS: Arc<dyn EventSink>;
}

pub fn active_poke_event_sink() -> Option<Arc<dyn EventSink>> {
    POKE_EVENTS.try_with(Arc::clone).ok()
}

pub fn create_active_poke_runner(
    run: Arc<dyn FrontendAgentRun>,
    composition: &RuntimeComposition,
) -> PokeRunner {
    let settings = composition.settings.clone();
    let make_api = composition.make_api_session.clone();
    let make_helpers = composition.make_helpers.clone();
    let registry = composition.registry.clone();
    let background = composition.background.clone();
    let hooks = composition.container.hooks.clone();
    let diagnostics = composition.container.runtime.diagnostics.clone();
    let cancellation_factory = composition.cancellation_factory.clone();
    let initial = api_session(run.conversation().as_ref())
        .map(|session| session.lock().selection.clone())
        .unwrap_or_default();
    Arc::new(move |question, context| {
        let selected = run.model();
        let fallback = |value: String, key: &str, initial: &str| {
            if value.is_empty() {
                settings
                    .get(key, "".into())
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .unwrap_or(initial)
                    .to_owned()
            } else {
                value
            }
        };
        let provider = fallback(selected.provider_id, "active_api", &initial.provider_id);
        let model = fallback(selected.model_id, "active_api_model", &initial.model_id);
        if provider.is_empty() || model.is_empty() {
            return Box::pin(async { Err("No active API model is configured for /poke".into()) });
        }
        let make_api = make_api.clone();
        let make_helpers = make_helpers.clone();
        let workdir = run.working_directory();
        let permission_policy = run.context().lock().permission_policy.clone();
        let isolated = Arc::new(registry.copy());
        let cancellation: Arc<Mutex<Option<Arc<dyn CancellationSource>>>> =
            Arc::new(Mutex::new(None));
        if let Some(mut tool) = isolated.get("shell") {
            let cwd = workdir.clone();
            let slot = cancellation.clone();
            let timeout = settings
                .get("shell_foreground_timeout_seconds", 60.into())
                .as_f64()
                .unwrap_or(60.);
            let shell = ShellTool::new(background.clone(), timeout);
            tool.handler = ToolHandler::sync(move |call| {
                let request = slot.lock().clone();
                shell.execute(call, &cwd, request.as_deref())
            });
            isolated.register(tool);
        }
        let catalog = Arc::new(RegistryToolCatalog::new(
            isolated.clone(),
            settings.clone(),
            None,
        ));
        let executor = Arc::new(RegistryToolExecutor {
            registry: isolated,
            catalog: catalog.clone(),
            permission_policy,
            event_sink: Arc::new(NullEventSink),
            hooks: hooks.clone(),
            diagnostics: diagnostics.clone(),
            cancellation_factory: cancellation_factory.clone(),
            mode: AgentMode::Agent,
            handler_context: Arc::new(WorkingDirectoryContext),
            bind_cancellation: Arc::new(move |next| *cancellation.lock() = next),
            prepare_result: None,
            sandbox_workspace: None,
        });
        Box::pin(async move {
            let api = Arc::new(Mutex::new(make_api(&provider, &model)));
            let mut helper = make_helpers(api);
            helper.configure_poke_tools(catalog, executor, &workdir);
            helper
                .poke(&question, &context, active_poke_event_sink())
                .await
        })
    })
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
pub fn poke_context(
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
