use super::run_tools::SubagentHandlerFactory;
use crate::{
    application::frontend::contracts::FrontendAgentRun,
    core::{
        models::{agent::ModelSelection, primitives::JsonMap},
        ports::{frontend_settings::PermissionSettings, settings::SettingsPort},
    },
    infrastructure::configuration::settings::SettingsAdapter,
    interfaces::headless::{
        bootstrap::HeadlessRunDependencies,
        command::{HeadlessInvocation, PreparedHeadless},
        server::{serve, ServeInvocation, ServeOptions, ServerError, ServerRun},
    },
};
pub use necli_runtime::composition::*;
use parking_lot::Mutex;
use serde_json::Value;
use std::sync::Arc;

struct InvocationSettings {
    base: SettingsAdapter,
    overrides: Arc<Mutex<JsonMap>>,
}
impl SettingsPort for InvocationSettings {
    fn get(&self, key: &str, default: Value) -> Value {
        self.overrides
            .lock()
            .get(key)
            .cloned()
            .unwrap_or_else(|| self.base.get(key, default))
    }
    fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        self.base.set_value(key, value)
    }
    fn set_values(&self, values: JsonMap) -> Result<(), String> {
        self.base.set_values(values)
    }
}

pub fn build_headless_invocation(
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
    cancelled: Option<Arc<dyn Fn() -> bool + Send + Sync>>,
) -> Result<HeadlessInvocation, String> {
    let settings_overrides = Arc::new(Mutex::new(JsonMap::new()));
    let settings = Arc::new(InvocationSettings {
        base: SettingsAdapter::for_invocation(None),
        overrides: settings_overrides.clone(),
    });
    let composition = create_runtime_composition_with_options(
        settings.clone(),
        make_integrations,
        subagent_handlers,
        None,
        cancelled,
    );
    composition.lifecycle.initialize_data()?;
    let container = Arc::new(composition.container);
    let open_runtime = {
        let lifecycle = composition.lifecycle.clone();
        let runtime = container.runtime.clone();
        Arc::new(move || {
            let lifecycle = lifecycle.clone();
            let runtime = runtime.clone();
            Box::pin(async move {
                lifecycle.attach_runtime(runtime)?;
                lifecycle.start(false).await.map(|_| ())
            }) as futures::future::BoxFuture<'static, Result<(), String>>
        })
    };
    let close_runtime = {
        let lifecycle = composition.lifecycle.clone();
        Arc::new(move || {
            let lifecycle = lifecycle.clone();
            Box::pin(async move { lifecycle.close().await })
                as futures::future::BoxFuture<'static, Result<(), String>>
        })
    };
    let services = HeadlessRunDependencies {
        providers: composition.provider_bundle.providers,
        settings: settings.clone(),
        settings_overrides,
        create_agent_run: Arc::new(move |opts| {
            container
                .create_agent_run(opts)
                .map(|run| run as Arc<dyn FrontendAgentRun>)
        }),
    };
    let selection = ModelSelection {
        provider_id: settings
            .get("active_api", "".into())
            .as_str()
            .unwrap_or_default()
            .into(),
        model_id: settings
            .get("active_api_model", "".into())
            .as_str()
            .unwrap_or_default()
            .into(),
        display_name: String::new(),
    };
    Ok(HeadlessInvocation {
        services,
        selection,
        permissions: composition.permissions as Arc<dyn PermissionSettings>,
        api_session: None,
        open_runtime,
        close_runtime,
    })
}

pub fn build_serve_invocation<'a>(
    make_integrations: IntegrationFactory,
    subagent_handlers: Option<SubagentHandlerFactory>,
) -> ServeInvocation<'a> {
    ServeInvocation::Start(Box::new(move |options| {
        Box::pin(async move {
            serve(options, move |options: &ServeOptions| {
                let invocation = build_headless_invocation(
                    make_integrations.clone(),
                    subagent_handlers.clone(),
                    None,
                )
                .map_err(ServerError::Execution)?;
                PreparedHeadless::from_server(invocation, options)
                    .map(|run| Box::new(run) as Box<dyn ServerRun>)
                    .map_err(ServerError::Configuration)
            })
            .await
            .map_err(|e| e.to_string())
        })
    }))
}
