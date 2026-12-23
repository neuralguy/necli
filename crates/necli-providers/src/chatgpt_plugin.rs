use super::{
    chatgpt::{
        auth::{chatgpt_auth_status, clear_chatgpt_auth},
        discovery::{discover_models, repair_default_model},
        transport::create_chatgpt_provider,
        usage::{clear_chatgpt_usage_cache, ChatGPTUsage, DEFAULT_USAGE},
    },
    config::{number, ApiConfiguration},
    provider_plugins::ProviderPlugin,
};
use crate::{
    core::{
        model_mapper::truthy,
        models::{
            primitives::JsonMap,
            providers::{ProviderCapabilities, ProviderTemplate},
        },
    },
    infrastructure::configuration::paths::APIS_FILE,
};
use std::sync::{Arc, LazyLock};

pub fn authentication_status(provider_id: &str) -> JsonMap {
    chatgpt_auth_status(provider_id)
}
pub fn cached_usage(provider_id: &str) -> JsonMap {
    DEFAULT_USAGE
        .get_current_chatgpt_usage(provider_id)
        .unwrap_or_default()
}
pub fn disconnect(provider_id: &str) -> Result<(), String> {
    clear_chatgpt_auth(provider_id).map_err(|e| e.to_string())?;
    clear_chatgpt_usage_cache(provider_id);
    Ok(())
}

pub static CHATGPT_PLUGIN: LazyLock<ProviderPlugin> = LazyLock::new(|| {
    create_chatgpt_plugin_with_usage(
        Arc::new(ApiConfiguration::new(APIS_FILE.clone())),
        DEFAULT_USAGE.clone(),
    )
});

pub fn create_chatgpt_plugin(configuration: Arc<ApiConfiguration>) -> ProviderPlugin {
    let mut plugin = CHATGPT_PLUGIN.clone();
    plugin.after_sync = Some(Arc::new(move |definition, discovered| {
        repair_default_model(definition, &configuration, discovered)
    }));
    plugin
}
/// Explicit account storage makes the same descriptor usable by independent runtimes.
pub fn create_chatgpt_plugin_with_usage(
    configuration: Arc<ApiConfiguration>,
    usage: Arc<ChatGPTUsage>,
) -> ProviderPlugin {
    let selected = usage.clone();
    let mut plugin = ProviderPlugin::new(
        &["chatgpt"],
        &[],
        Arc::new(move |d, m, _, kwargs| {
            let mut provider = create_chatgpt_provider(d, m, kwargs);
            provider.usage = selected.clone();
            Ok(Box::new(provider))
        }),
    );
    plugin.auth_kind = "oauth".into();
    let source = usage.clone();
    plugin.authenticated = Some(Arc::new(move |id| source.auth.chatgpt_auth_status(id)));
    let source = usage.clone();
    plugin.usage = Some(Arc::new(move |id| {
        source.get_current_chatgpt_usage(id).unwrap_or_default()
    }));
    let source = usage.clone();
    plugin.authenticate = Some(Arc::new(move |id, proxy, options| {
        let source = source.clone();
        Box::pin(async move {
            let open = options.get("open_browser").is_none_or(truthy);
            let timeout = options.get("timeout").and_then(number).unwrap_or(1800.);
            source
                .auth
                .login_chatgpt(&id, open, timeout, &proxy)
                .await
                .map_err(|e| e.to_string())?;
            source.clear_chatgpt_usage_cache(&id);
            Ok(())
        })
    }));
    let source = usage.clone();
    plugin.disconnect = Some(Arc::new(move |id| {
        source
            .auth
            .clear_chatgpt_auth(id)
            .map_err(|e| e.to_string())?;
        source.clear_chatgpt_usage_cache(id);
        Ok(())
    }));
    let source = usage.clone();
    plugin.refresh_usage = Some(Arc::new(move |id, force, proxy| {
        let source = source.clone();
        Box::pin(async move {
            source.refresh_chatgpt_usage(&id, force, &proxy).await;
            Ok(())
        })
    }));
    let source = usage.clone();
    plugin.available_resets = Some(Arc::new(move |id, proxy| {
        let source = source.clone();
        Box::pin(async move { source.available_resets(&id, &proxy).await })
    }));
    let source = usage.clone();
    plugin.reset_limits = Some(Arc::new(move |id, proxy| {
        let source = source.clone();
        Box::pin(async move { source.reset_limits(&id, &proxy).await })
    }));
    let source = usage.clone();
    plugin.subscribe_usage = Some(Arc::new(move |id, listener| {
        source.subscribe_chatgpt_usage(id, listener)
    }));
    plugin.schedule_usage_refresh = Some(Arc::new(move |id, force, proxy| {
        usage.schedule_chatgpt_usage_refresh(id, force, proxy)
    }));
    plugin.configurable = false;
    plugin.discovery = Some(Arc::new(|d| {
        Box::pin(async move { Ok(discover_models(&d).await) })
    }));
    plugin.after_sync = Some(Arc::new(move |definition, discovered| {
        repair_default_model(definition, &configuration, discovered)
    }));
    plugin.templates = vec![ProviderTemplate {
        id: "chatgpt".into(),
        name: "ChatGPT OAuth".into(),
        provider_type: "chatgpt".into(),
        api_format: "openai".into(),
        base_url: "https://chatgpt.com/backend-api/codex".into(),
        onboarding_order: Some(0),
        capabilities: ProviderCapabilities {
            auth_kind: "oauth".into(),
            model_discovery: true,
            usage_reporting: true,
            configurable: false,
            ..Default::default()
        },
        ..Default::default()
    }];
    plugin
}
