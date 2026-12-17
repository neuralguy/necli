//! Compose one live run with a messenger as its only frontend.
use super::{
    headless_root::{create_runtime_composition, RuntimeComposition},
    integrations::{create_integration_service, RuntimeIntegrationService},
};
use crate::{
    application::{
        agent::{
            interactive_lifecycle::LiveDelivery, interactive_services::recorded_continuation,
            main_lifecycle::start_working_round, runner::AgentRun,
            subagent_api::MAX_SUBAGENT_CONCURRENCY,
        },
        frontend::{
            contracts::{api_session, AgentRunOptions, FrontendAgentRun},
            dependencies::FrontendServices,
            maintenance::FrontendMaintenanceService,
        },
        tools::service::ToolService,
    },
    core::ports::settings::SettingsPort,
    infrastructure::{
        configuration::{lsp::LspConfig, mcp::McpConfig, settings::SettingsAdapter},
        integrations::runtime::IntegrationRuntime,
    },
    resources::prompts::session::COMPRESS_PROMPT,
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use std::{
    future::Future,
    path::{Path, PathBuf},
    sync::{Arc, OnceLock},
};

pub type MessengerServices = FrontendServices<IntegrationRuntime, McpConfig, LspConfig>;
pub trait MessengerSession: Send + Sync {
    fn serve(&self) -> BoxFuture<'_, Result<(), String>>;
    fn close(&self) -> BoxFuture<'_, Result<(), String>>;
}
pub type MakeSession = fn(
    Arc<AgentRun>,
    Arc<MessengerServices>,
    FrontendMaintenanceService,
    &RuntimeComposition,
    &Path,
) -> Result<Box<dyn MessengerSession>, String>;

fn create_messenger_run(
    workdir: &Path,
    name: &str,
    composition: &RuntimeComposition,
) -> Result<Arc<AgentRun>, String> {
    let settings = &composition.settings;
    let provider_id = settings
        .get("active_api", "".into())
        .as_str()
        .unwrap_or_default()
        .to_string();
    let model_id = settings
        .get("active_api_model", "".into())
        .as_str()
        .unwrap_or_default()
        .to_string();
    // The configuration lookup can fail for an existing provider. Do not
    // flatten that error into "no active model"; the caller can repair the
    // profile after correcting the provider parameters.
    let provider = composition
        .provider_bundle
        .providers
        .try_get_provider(&provider_id)?
        .filter(|provider| provider.enabled && !model_id.is_empty())
        .ok_or_else(|| {
            format!(
            "No active API model configured. Select a provider and model before starting {name}"
        )
        })?;
    let display_name = provider
        .models
        .iter()
        .find(|m| m.model_id == model_id)
        .map(|m| m.display_name.clone())
        .unwrap_or_else(|| model_id.clone());
    let working_directory = workdir.to_string_lossy().into_owned();
    let session = composition
        .container
        .session_service
        .create(&working_directory)?;
    let api = (composition.make_api_session)(&provider_id, &model_id);
    composition.container.create_agent_run(AgentRunOptions {
        provider_id,
        model_id,
        display_name,
        working_directory,
        session: Some(Arc::new(Mutex::new(session))),
        api_session: Some(Arc::new(Mutex::new(api))),
        delivery: Some(Arc::new(LiveDelivery)),
        continuation: Some(Arc::new(recorded_continuation)),
        working_round: Some(Arc::new(start_working_round)),
        background: true,
        subagent_max_concurrency: settings
            .get("subagent.max_concurrency", MAX_SUBAGENT_CONCURRENCY.into())
            .as_i64()
            .unwrap_or(MAX_SUBAGENT_CONCURRENCY),
        ..Default::default()
    })
}
pub fn create_messenger_services(
    composition: &RuntimeComposition,
    run: &Arc<AgentRun>,
    integrations: Arc<RuntimeIntegrationService>,
) -> Result<(Arc<MessengerServices>, FrontendMaintenanceService), String> {
    let container = &composition.container;
    let registry = composition.provider_bundle.registry.clone();
    let services = Arc::new(container.frontend_services(
        run.clone(),
        composition.provider_bundle.providers.clone(),
        Arc::new(ToolService::new(
            container.runtime.tool_catalog.clone(),
            composition.settings.clone(),
        )),
        integrations,
        composition.settings.clone(),
        Some(composition.permissions.clone()),
        Arc::new(move || registry.invalidate_provider_instances()),
        None,
        None,
    ));
    let recap = Arc::new((composition.make_helpers)(api_session(
        run.conversation().as_ref(),
    )?));
    let helpers = composition.make_helpers.clone();
    let owner = run.clone();
    let maintenance = FrontendMaintenanceService::new(
        services.sessions.clone(),
        Arc::new(move |source| {
            let recap = recap.clone();
            Box::pin(async move { recap.recap(&source).await })
        }),
        Arc::new(move |prompt, action| {
            let run = owner.clone();
            let helpers = helpers.clone();
            Box::pin(async move {
                let session = api_session(run.conversation().as_ref())?;
                helpers(session).compress_history(&prompt, &action).await
            })
        }),
        COMPRESS_PROMPT.into(),
    );
    Ok((services, maintenance))
}
pub async fn serve_messenger(
    workdir: PathBuf,
    name: &str,
    make_session: MakeSession,
) -> Result<(), String> {
    let settings: Arc<dyn SettingsPort> = Arc::new(SettingsAdapter::for_invocation(None));
    let integrations = Arc::new(OnceLock::new());
    let owner = integrations.clone();
    let composition = create_runtime_composition(
        settings,
        Arc::new(move |registry| {
            let service = create_integration_service(registry);
            let _ = owner.set(service.clone());
            service
        }),
        None,
    );
    let lifecycle = composition.lifecycle.clone();
    let result = async {
        lifecycle.initialize_data()?;
        let run = create_messenger_run(&workdir, name, &composition)?;
        let result = async {
            lifecycle.attach_runtime(run.runtime.clone())?;
            let (services, maintenance) = create_messenger_services(
                &composition,
                &run,
                integrations
                    .get()
                    .ok_or("Missing integration service")?
                    .clone(),
            )?;
            let session = make_session(run.clone(), services, maintenance, &composition, &workdir)?;
            let result = run_until_signal(async {
                lifecycle.start(true).await?;
                session.serve().await
            })
            .await;
            result.and(session.close().await)
        }
        .await;
        result.and(run.close().await)
    }
    .await;
    result.and(lifecycle.close().await)
}
pub async fn run_until_signal(
    serve: impl Future<Output = Result<(), String>>,
) -> Result<(), String> {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut interrupt = signal(SignalKind::interrupt()).map_err(|e| e.to_string())?;
        let mut terminate = signal(SignalKind::terminate()).map_err(|e| e.to_string())?;
        tokio::select! {result=serve=>result,_=interrupt.recv()=>Ok(()),_=terminate.recv()=>Ok(())}
    }
    #[cfg(not(unix))]
    tokio::select! {result=serve=>result,result=tokio::signal::ctrl_c()=>result.map_err(|e|e.to_string())}
}
