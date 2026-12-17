use crate::{
    application::{
        agent::subagent_api::MAX_SUBAGENT_CONCURRENCY,
        conversation::SharedApiSession,
        frontend::contracts::{AgentRunFactory, AgentRunOptions, FrontendAgentRun},
        permissions::policy::{AllowAllPermissionPolicy, ConfiguredPermissionPolicy},
        providers::service::ProviderService,
    },
    core::{
        model_mapper::string_repr,
        models::{
            agent::ModelSelection,
            interaction::{PollAnswer, PollRequest},
            permission::{PermissionDecision, PermissionRequest},
            primitives::JsonMap,
            providers::ProviderCommand,
        },
        ports::{
            events::EventSink, frontend_settings::PermissionSettings,
            interaction::UserInteractionPort, permission::PermissionPolicy, settings::SettingsPort,
        },
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::Arc;

/// Only the services consumed by unattended commands and run creation.
#[derive(Clone)]
pub struct HeadlessRunDependencies {
    pub providers: Arc<ProviderService>,
    pub settings: Arc<dyn SettingsPort>,
    pub create_agent_run: AgentRunFactory,
    pub settings_overrides: Arc<Mutex<JsonMap>>,
}

pub struct UnsupportedInteractionPort;

impl UserInteractionPort for UnsupportedInteractionPort {
    fn poll(&self, _request: PollRequest) -> BoxFuture<'_, Result<Vec<PollAnswer>, String>> {
        Box::pin(async { Err("Poll interaction is unsupported in this interface".into()) })
    }
}

struct DenyConfirmationPolicy;

impl PermissionPolicy for DenyConfirmationPolicy {
    fn decide(&self, request: PermissionRequest) -> BoxFuture<'_, PermissionDecision> {
        Box::pin(async move {
            PermissionDecision{allowed:false,
            reason:format!("User denied execution of '{}' because permission confirmation is unavailable in headless mode",request.operation)}
        })
    }
}

pub fn select_api_model(
    providers: &ProviderService,
    provider_id: &str,
    selection: &ModelSelection,
) -> Result<String, String> {
    let provider = providers
        .try_get_provider(provider_id)?
        .ok_or_else(|| format!("API provider not found: {provider_id}"))?;
    if !selection.model_id.is_empty()
        && provider
            .models
            .iter()
            .any(|m| m.model_id == selection.model_id)
    {
        return Ok(selection.model_id.clone());
    }
    let model_id = if provider.default_model.is_empty() {
        provider
            .models
            .first()
            .map(|m| m.model_id.clone())
            .unwrap_or_default()
    } else {
        provider.default_model
    };
    if model_id.is_empty() {
        return Err(format!(
            "API provider has no models configured: {provider_id}"
        ));
    }
    Ok(model_id)
}

pub fn resolve_api_model_override(
    providers: &ProviderService,
    provider_id: &str,
    model_arg: &str,
) -> String {
    let normalized = model_arg.trim();
    providers
        .get_provider(provider_id)
        .and_then(|p| {
            p.models
                .into_iter()
                .find(|m| m.model_id == normalized || m.display_name == normalized)
        })
        .map_or_else(|| normalized.into(), |m| m.model_id)
}

pub fn setup_ephemeral_provider(
    providers: &ProviderService,
    base_url: &str,
    api_key: &str,
    model_id: &str,
) -> Result<ModelSelection, String> {
    let provider_id = "__run_override__";
    providers.execute(ProviderCommand {
        provider_id: provider_id.into(),
        action: "ephemeral".into(),
        values: json!({
            "name":"run-override","base_url":base_url,"api_format":"openai",
            "models":[{"id":model_id,"display_name":model_id}],"default_model":model_id,
            "api_key":api_key,"requires_auth":!api_key.is_empty(),
        })
        .as_object()
        .unwrap()
        .clone(),
    })?;
    Ok(ModelSelection {
        provider_id: provider_id.into(),
        model_id: model_id.into(),
        display_name: model_id.into(),
    })
}

pub fn apply_key_override(
    providers: &ProviderService,
    selection: &ModelSelection,
    api_key: &str,
) -> Result<(), String> {
    let provider_id = &selection.provider_id;
    let provider = providers
        .try_get_provider(provider_id)?
        .ok_or_else(|| format!("API provider not found: {provider_id}"))?;
    if !provider.descriptor.capabilities.accepts_api_key_override() {
        return Err(format!("Stored key is missing for provider {}, key override supports providers with API-key authentication",string_repr(provider_id)));
    }
    let mut configuration = provider.configuration;
    configuration.shift_remove("id");
    let provider_type = configuration
        .shift_remove("type")
        .ok_or("Missing provider configuration type")?;
    configuration.insert("provider_type".into(), provider_type);
    configuration.insert("api_key".into(), api_key.into());
    providers.execute(ProviderCommand {
        provider_id: provider_id.clone(),
        action: "ephemeral".into(),
        values: configuration,
    })?;
    Ok(())
}

pub fn configure_headless_model(
    services: &HeadlessRunDependencies,
    selection: &ModelSelection,
    api: Option<&str>,
    base_url: Option<&str>,
    model: Option<&str>,
    api_key: &str,
) -> Result<ModelSelection, String> {
    let providers = services.providers.as_ref();
    let model = model.map(str::trim).filter(|m| !m.is_empty());
    if let Some(base) = base_url.filter(|s| !s.is_empty()) {
        let model = model.ok_or("--model is required with --base-url")?;
        return setup_ephemeral_provider(providers, base, api_key, model);
    }
    let provider_id = api
        .filter(|s| !s.is_empty())
        .unwrap_or(&selection.provider_id);
    if provider_id.is_empty() {
        return Err("No API provider selected. Configure a provider first or use --api".into());
    }
    let mut model_id = select_api_model(providers, provider_id, selection)?;
    if let Some(model) = model {
        model_id = resolve_api_model_override(providers, provider_id, model);
    }
    let selection = ModelSelection {
        provider_id: provider_id.into(),
        display_name: model_id.clone(),
        model_id,
    };
    if !api_key.is_empty() {
        apply_key_override(providers, &selection, api_key)?;
    }
    Ok(selection)
}

pub struct HeadlessRunOptions<'a> {
    pub selection: ModelSelection,
    pub event_sink: Arc<dyn EventSink>,
    pub permissions: Arc<dyn PermissionSettings>,
    pub workdir: &'a str,
    pub api_session: Option<SharedApiSession>,
    pub mode: &'a str,
    pub allow_all: bool,
}

fn max_concurrency(settings: &dyn SettingsPort) -> Result<i64, String> {
    match settings.get("subagent.max_concurrency", MAX_SUBAGENT_CONCURRENCY.into()) {
        Value::Number(v) => v.as_i64().ok_or("Invalid subagent max_concurrency".into()),
        Value::String(v) => v
            .parse()
            .map_err(|_| "Invalid subagent max_concurrency".into()),
        _ => Err("Invalid subagent max_concurrency".into()),
    }
}

pub fn create_headless_run(
    services: &HeadlessRunDependencies,
    options: HeadlessRunOptions<'_>,
) -> Result<Arc<dyn FrontendAgentRun>, String> {
    let policy: Arc<dyn PermissionPolicy> = if options.allow_all {
        Arc::new(AllowAllPermissionPolicy)
    } else {
        Arc::new(ConfiguredPermissionPolicy {
            decision_lookup: Arc::new(move |operation| options.permissions.get_decision(operation)),
            confirmation_policy: Arc::new(DenyConfirmationPolicy),
        })
    };
    (services.create_agent_run)(AgentRunOptions {
        provider_id: options.selection.provider_id,
        display_name: if options.selection.display_name.is_empty() {
            options.selection.model_id.clone()
        } else {
            options.selection.display_name
        },
        model_id: options.selection.model_id,
        working_directory: options.workdir.into(),
        mode: options.mode.into(),
        api_session: options.api_session,
        event_sink: Some(options.event_sink),
        permission_policy: Some(policy),
        subagent_max_concurrency: max_concurrency(services.settings.as_ref())?,
        interaction_port: Some(Arc::new(UnsupportedInteractionPort)),
        ..Default::default()
    })
}
