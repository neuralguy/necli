use super::{
    base::{array, map, normalize_proxy_url},
    config::{number, ApiConfiguration},
    model_discovery::ModelDiscovery,
    provider_plugins::{ProviderPlugin, ProviderPluginRegistry, Unsubscribe},
    registry::ProviderRegistry,
};
use crate::core::{
    model_mapper::{value_repr, truthy},
    models::{
        constants::DEFAULT_CONTEXT_LIMIT, primitives::JsonMap,
        provider_definitions::ApiProviderDefinition, providers::*,
    },
    ports::providers::ProviderAdminPort,
};
use futures::future::BoxFuture;
use serde_json::{json, Value};
use std::sync::Arc;

pub struct ProviderAdminAdapter {
    configuration: Arc<ApiConfiguration>,
    registry: Arc<ProviderRegistry>,
    plugins: Arc<ProviderPluginRegistry>,
    discovery: Arc<dyn ModelDiscovery>,
}
fn action(id: &str, label: &str) -> ProviderAction {
    ProviderAction {
        id: id.into(),
        label: label.into(),
        enabled: true,
    }
}
fn field<'a>(values: &'a JsonMap, key: &str) -> Result<&'a Value, String> {
    values.get(key).ok_or_else(|| format!("'{key}'"))
}
fn text<'a>(values: &'a JsonMap, key: &str) -> &'a str {
    values.get(key).and_then(Value::as_str).unwrap_or_default()
}
fn required<'a>(values: &'a JsonMap, key: &str) -> Result<&'a str, String> {
    field(values, key)?
        .as_str()
        .ok_or_else(|| format!("Invalid {key}"))
}
fn index(values: &JsonMap) -> Result<i64, String> {
    field(values, "index")?
        .as_i64()
        .ok_or_else(|| "API key index out of range".into())
}

impl ProviderAdminAdapter {
    pub fn new(
        configuration: Arc<ApiConfiguration>,
        registry: Arc<ProviderRegistry>,
        plugins: Arc<ProviderPluginRegistry>,
        discovery: Arc<dyn ModelDiscovery>,
    ) -> Self {
        Self {
            configuration,
            registry,
            plugins,
            discovery,
        }
    }
    fn lookup(&self, id: &str) -> Result<(ApiProviderDefinition, Arc<ProviderPlugin>), String> {
        let definition = self
            .registry
            .get_definition(id)
            .ok_or_else(|| id.to_owned())?;
        let plugin = self.plugins.get(&definition)?;
        Ok((definition, plugin))
    }
    pub fn try_get_auth_flow(&self, id: &str) -> Result<AuthFlow, String> {
        let (definition, plugin) = self.lookup(id)?;
        let mut details = JsonMap::new();
        let authenticated = if let Some(get) = &plugin.authenticated {
            details = get(id);
            details.get("authenticated").is_some_and(truthy)
        } else {
            !self.configuration.get_api_credentials(id).is_empty()
        };
        let status = if authenticated {
            "authenticated"
        } else if definition.requires_auth && plugin.auth_kind != "none" {
            "authentication_required"
        } else {
            "ready"
        };
        Ok(AuthFlow {
            provider_id: id.into(),
            authenticated,
            status: status.into(),
            details,
        })
    }
    pub fn try_get_provider(&self, id: &str) -> Result<Option<ProviderView>, String> {
        let Some(d) = self.registry.get_definition(id) else {
            return Ok(None);
        };
        let plugin = self.plugins.get(&d)?;
        let auth = self.try_get_auth_flow(id)?;
        let prompt = match d.extra.get("prompt_cache") {
            None => plugin.prompt_cache_default,
            Some(Value::Bool(v)) => *v,
            Some(Value::String(s)) => match s.to_lowercase().as_str() {
                "auto" => d
                    .models
                    .iter()
                    .any(|m| m.id.to_lowercase().contains("claude")),
                "on" => true,
                "off" => false,
                _ => plugin.prompt_cache_default,
            },
            Some(v) => return Err(format!("Invalid prompt_cache value: {}", value_repr(v))),
        };
        let capabilities = ProviderCapabilities {
            auth_kind: if d.requires_auth {
                plugin.auth_kind.clone()
            } else {
                "none".into()
            },
            model_discovery: plugin.supports_discovery(&d),
            usage_reporting: plugin.usage.is_some(),
            configurable: plugin.configurable,
            composite: plugin.composite,
            prompt_cache: PromptCacheCapability::EXPLICIT,
            streaming: d.streaming,
            native_tools: true,
        };
        let mut actions = vec![action("models", "Models"), action("streaming", "Streaming")];
        if plugin.configurable {
            actions.extend([action("edit", "Edit"), action("remove", "Remove")]);
        }
        match plugin.auth_kind.as_str() {
            "api_key" => actions.extend([
                action("credentials", "Credentials"),
                action("prompt_cache", "Prompt cache"),
            ]),
            "oauth" => actions.extend([
                action("authenticate", "Connect"),
                ProviderAction {
                    enabled: auth.authenticated,
                    ..action("disconnect", "Disconnect")
                },
            ]),
            _ => {}
        }
        let configuration = map(json!(d));
        let models = d
            .models
            .into_iter()
            .map(|m| ModelConfigurationView {
                provider_id: id.into(),
                model_id: m.id,
                display_name: m.display_name,
                context_window: m.context_window,
                input_price: m.input_price,
                output_price: m.output_price,
            })
            .collect();
        Ok(Some(ProviderView {
            descriptor: ProviderDescriptor {
                id: d.id,
                name: d.name,
                capabilities,
                templates: vec![],
            },
            enabled: d.enabled,
            base_url: d.base_url,
            models,
            default_model: d.default_model,
            streaming: d.streaming,
            prompt_cache: prompt,
            prompt_cache_default: plugin.prompt_cache_default,
            authenticated: auth.authenticated,
            status: auth.status,
            actions,
            configuration,
        }))
    }
    pub fn try_get_usage(&self, id: &str) -> Result<UsageSnapshot, String> {
        let (_, plugin) = self.lookup(id)?;
        let values = if let Some(lookup) = &plugin.usage {
            lookup(id)
        } else {
            map(json!({"balance":self.configuration.get_provider_balance(id)}))
        };
        Ok(UsageSnapshot {
            provider_id: id.into(),
            values,
        })
    }
    pub fn try_subscribe_usage(
        &self,
        id: &str,
        listener: Arc<dyn Fn(UsageSnapshot) + Send + Sync>,
    ) -> Result<Unsubscribe, String> {
        let (_, plugin) = self.lookup(id)?;
        let subscribe = plugin
            .subscribe_usage
            .as_ref()
            .ok_or_else(|| format!("Provider '{id}' has no usage subscription"))?;
        let provider_id = id.to_owned();
        Ok(subscribe(
            id,
            Arc::new(move |values| {
                listener(UsageSnapshot {
                    provider_id: provider_id.clone(),
                    values,
                })
            }),
        ))
    }
    pub fn try_schedule_usage_refresh(&self, id: &str, force: bool) -> Result<(), String> {
        let (d, plugin) = self.lookup(id)?;
        if let Some(schedule) = &plugin.schedule_usage_refresh {
            schedule(id, force, &self.registry.effective_proxy(&d));
        }
        Ok(())
    }
}
impl ProviderAdminPort for ProviderAdminAdapter {
    fn list_providers(&self) -> Vec<ProviderView> {
        self.registry
            .get_definitions()
            .keys()
            .filter_map(|id| self.get_provider(id))
            .collect()
    }
    fn try_get_provider(&self, id: &str) -> Result<Option<ProviderView>, String> {
        ProviderAdminAdapter::try_get_provider(self, id)
    }
    fn get_provider(&self, id: &str) -> Option<ProviderView> {
        self.try_get_provider(id).unwrap_or_else(|e| {
            log::warn!("Failed to read provider {id}: {e}");
            None
        })
    }
    fn get_auth_flow(&self, id: &str) -> AuthFlow {
        self.try_get_auth_flow(id).unwrap_or_else(|e| AuthFlow {
            provider_id: id.into(),
            status: e,
            ..Default::default()
        })
    }
    fn update_provider(&self, command: ProviderCommand) -> Result<ProviderView, String> {
        let id = command.provider_id;
        let current = self
            .registry
            .get_definition(&id)
            .unwrap_or_else(|| ApiProviderDefinition {
                id: id.clone(),
                name: id.clone(),
                r#type: "openai_compatible".into(),
                ..Default::default()
            });
        let mut values = map(json!(current));
        values.shift_remove("id");
        values.shift_remove("type");
        values.insert("provider_type".into(), current.r#type.clone().into());
        let mut updates = command.values;
        if let Some(raw) = updates.get_mut("proxy") {
            let proxy = normalize_proxy_url(raw.as_str().ok_or("Invalid proxy URL")?)?;
            if !proxy.is_empty() {
                let url = url::Url::parse(&proxy).map_err(|_| "Invalid proxy URL")?;
                if !url.has_host()
                    || proxy.chars().any(char::is_whitespace)
                    || url.port() == Some(0)
                {
                    return Err("Invalid proxy URL".into());
                }
            }
            *raw = proxy.into();
        }
        let kind = updates
            .shift_remove("type")
            .unwrap_or_else(|| current.r#type.into());
        updates.entry("provider_type").or_insert(kind);
        values.extend(updates);
        let name = values.shift_remove("name").unwrap_or_default();
        let url = values.shift_remove("base_url").unwrap_or_default();
        self.configuration.add_api_config(
            &id,
            name.as_str().unwrap_or_default(),
            url.as_str().unwrap_or_default(),
            &values,
        )?;
        self.registry.reload_providers();
        self.try_get_provider(&id)?.ok_or(id)
    }
    fn remove_provider(&self, id: &str) -> Result<bool, String> {
        let changed = self.configuration.remove_api_config(id)?;
        self.registry.reload_providers();
        Ok(changed)
    }
    fn set_credentials(&self, id: &str, credentials: Vec<JsonMap>) -> Result<(), String> {
        self.configuration.set_api_credentials(
            id,
            &credentials
                .into_iter()
                .map(Value::Object)
                .collect::<Vec<_>>(),
        )
    }
    fn discover_models(&self, id: &str) -> Result<Vec<ModelConfigurationView>, String> {
        self.discovery
            .discover_models(id)?
            .into_iter()
            .map(|v| {
                Ok(ModelConfigurationView {
                    provider_id: id.into(),
                    model_id: v["id"].as_str().ok_or("Missing model id")?.into(),
                    display_name: v["display_name"]
                        .as_str()
                        .ok_or("Missing model name")?
                        .into(),
                    context_window: v["context_window"]
                        .as_i64()
                        .ok_or("Missing context window")?,
                    input_price: number(&v["input_price"]).ok_or("Missing input price")?,
                    output_price: number(&v["output_price"]).ok_or("Missing output price")?,
                })
            })
            .collect()
    }
    fn get_usage(&self, id: &str) -> UsageSnapshot {
        self.try_get_usage(id).unwrap_or_else(|e| {
            log::warn!("Failed to read usage for {id}: {e}");
            UsageSnapshot {
                provider_id: id.into(),
                ..Default::default()
            }
        })
    }
    fn set_prompt_cache(&self, id: &str, enabled: bool) -> Result<bool, String> {
        let changed = self.configuration.set_provider_prompt_cache(id, enabled)?;
        self.registry.reload_providers();
        Ok(changed)
    }
    fn set_streaming(&self, id: &str, enabled: bool) -> Result<bool, String> {
        let changed = self.configuration.set_provider_streaming(id, enabled)?;
        self.registry.reload_providers();
        Ok(changed)
    }
    fn templates(&self) -> Vec<ProviderTemplate> {
        self.plugins.templates()
    }
    fn credentials(&self, id: &str) -> Vec<JsonMap> {
        self.configuration
            .get_api_credentials(id)
            .into_iter()
            .map(map)
            .collect()
    }
    fn authenticate<'a>(
        &'a self,
        id: &'a str,
        options: JsonMap,
    ) -> BoxFuture<'a, Result<AuthFlow, String>> {
        Box::pin(async move {
            let (d, plugin) = self.lookup(id)?;
            let auth = plugin
                .authenticate
                .as_ref()
                .ok_or_else(|| format!("Provider '{id}' has no authentication flow"))?;
            auth(id.into(), self.registry.effective_proxy(&d), options).await?;
            self.try_get_auth_flow(id)
        })
    }
    fn disconnect(&self, id: &str) -> Result<AuthFlow, String> {
        let (_, plugin) = self.lookup(id)?;
        if let Some(disconnect) = &plugin.disconnect {
            disconnect(id)?;
        } else {
            self.set_credentials(id, vec![])?;
        }
        self.try_get_auth_flow(id)
    }
    fn sync_models(&self, id: &str, replace: bool) -> Result<JsonMap, String> {
        self.discovery.sync_models(id, replace)
    }
    fn refresh_usage<'a>(
        &'a self,
        id: &'a str,
        force: bool,
    ) -> BoxFuture<'a, Result<UsageSnapshot, String>> {
        Box::pin(async move {
            let (d, plugin) = self.lookup(id)?;
            if let Some(refresh) = &plugin.refresh_usage {
                refresh(id.into(), force, self.registry.effective_proxy(&d)).await?;
            }
            self.try_get_usage(id)
        })
    }
    fn available_resets<'a>(&'a self, id: &'a str) -> BoxFuture<'a, Result<u64, String>> {
        Box::pin(async move {
            let (d, plugin) = self.lookup(id)?;
            let Some(available) = &plugin.available_resets else {
                return Ok(0);
            };
            available(id.into(), self.registry.effective_proxy(&d)).await
        })
    }
    fn reset_limits<'a>(&'a self, id: &'a str) -> BoxFuture<'a, Result<LimitResetOutcome, String>> {
        Box::pin(async move {
            let (d, plugin) = self.lookup(id)?;
            let reset = plugin
                .reset_limits
                .as_ref()
                .ok_or("Limit resets are not supported")?;
            reset(id.into(), self.registry.effective_proxy(&d)).await
        })
    }
    fn subscribe_usage(
        &self,
        id: &str,
        listener: Arc<dyn Fn(UsageSnapshot) + Send + Sync>,
    ) -> Unsubscribe {
        self.try_subscribe_usage(id, listener).unwrap_or_else(|e| {
            log::warn!("{e}");
            Arc::new(|| {})
        })
    }
    fn schedule_usage_refresh(&self, id: &str, force: bool) {
        if let Err(e) = self.try_schedule_usage_refresh(id, force) {
            log::warn!("{e}");
        }
    }
    fn resolve_model(&self, query: &str) -> Option<(String, String)> {
        self.registry.resolve_api_model(query)
    }
    fn routers(&self) -> Vec<JsonMap> {
        self.configuration
            .list_routers()
            .into_iter()
            .map(map)
            .collect()
    }
    fn execute(&self, command: ProviderCommand) -> Result<Value, String> {
        let id = command.provider_id.as_str();
        let mut values = command.values.clone();
        let config = &self.configuration;
        match command.action.as_str() {
            "update" => return self.update_provider(command).map(|view| json!(view)),
            "remove" => return self.remove_provider(id).map(Value::from),
            "prompt_cache" => {
                return self
                    .set_prompt_cache(id, truthy(field(&values, "enabled")?))
                    .map(Value::from)
            }
            "streaming" => {
                return self
                    .set_streaming(id, truthy(field(&values, "enabled")?))
                    .map(Value::from)
            }
            "credentials" => {
                config.set_api_credentials(id, array(field(&values, "credentials")?))?
            }
            "api_key" => config.set_api_key(id, required(&values, "key")?)?,
            "credential_add" => config.add_api_credential(
                id,
                required(&values, "api_key")?,
                text(&values, "proxy"),
                text(&values, "name"),
            )?,
            "credential_remove" => config.remove_api_credential(id, index(&values)?)?,
            "credential_main" => config.set_main_api_credential(id, index(&values)?)?,
            "credential_update" => {
                let idx = index(&values)?;
                values.shift_remove("index");
                for (name, value) in values {
                    match name.as_str() {
                        "name" => config.set_api_credential_name(
                            id,
                            idx,
                            value.as_str().ok_or("Invalid credential name")?,
                        )?,
                        "proxy" => config.update_api_credential_proxy(
                            id,
                            idx,
                            value.as_str().ok_or("Invalid credential proxy")?,
                        )?,
                        "balance" => config.set_api_credential_balance(
                            id,
                            idx,
                            number(&value).unwrap_or_default(),
                        )?,
                        "rpm" => config.set_api_credential_rpm(
                            id,
                            idx,
                            number(&value).unwrap_or_default(),
                        )?,
                        _ => return Err(format!("'{name}'")),
                    }
                }
            }
            "model_add" => {
                config.add_model_to_provider(
                    id,
                    required(&values, "model_id")?,
                    text(&values, "display_name"),
                    values
                        .get("context_window")
                        .and_then(Value::as_i64)
                        .unwrap_or(DEFAULT_CONTEXT_LIMIT),
                    values
                        .get("input_price")
                        .and_then(number)
                        .unwrap_or_default(),
                    values
                        .get("output_price")
                        .and_then(number)
                        .unwrap_or_default(),
                )?;
            }
            "model_remove" => {
                config.remove_model_from_provider(id, required(&values, "model_id")?)?;
            }
            "template_create" => {
                let template_id = values.shift_remove("template_id").ok_or("template_id")?;
                let template = self
                    .templates()
                    .into_iter()
                    .find(|t| t.id == template_id)
                    .ok_or("Unknown provider template")?;
                let mut defaults = template.defaults;
                defaults.extend(values);
                for (key, value) in [
                    ("name", template.name),
                    ("base_url", template.base_url),
                    ("provider_type", template.provider_type),
                    ("api_format", template.api_format),
                ] {
                    defaults.entry(key).or_insert(Value::String(value));
                }
                return self
                    .update_provider(ProviderCommand {
                        provider_id: id.into(),
                        values: defaults,
                        ..Default::default()
                    })
                    .map(|view| json!(view));
            }
            "ephemeral" => {
                let key = values.shift_remove("api_key").unwrap_or_else(|| json!(""));
                let kind = values
                    .shift_remove("provider_type")
                    .unwrap_or_else(|| json!("openai_compatible"));
                values.insert("type".into(), kind);
                values.insert("id".into(), id.into());
                let mut extra = values.shift_remove("extra").map(map).unwrap_or_default();
                extra.insert(
                    "ephemeral_credentials".into(),
                    json!([{"key":key,"proxy":text(&values,"proxy")}]),
                );
                values.insert("extra".into(), Value::Object(extra));
                let definition =
                    serde_json::from_value(Value::Object(values)).map_err(|e| e.to_string())?;
                self.registry.register_ephemeral_provider(definition);
                return Ok(json!(self.try_get_provider(id)?));
            }
            "router_save" => {
                config.save_router(
                    id,
                    required(&values, "name")?,
                    array(field(&values, "routes")?),
                )?;
            }
            "router_settings" => {
                config.set_router_settings(id, &values)?;
            }
            "router_enabled" => {
                config.set_router_enabled(id, truthy(field(&values, "enabled")?))?;
            }
            "router_remove" => {
                config.remove_router(id)?;
            }
            "router_move" => {
                config.move_router_route(
                    id,
                    index(&values)?,
                    field(&values, "offset")?.as_i64().ok_or("Invalid offset")?,
                )?;
            }
            "router_balance" => return Ok(config.get_router_balance(id).into()),
            "reload" => {}
            other => return Err(format!("Unknown provider command '{other}'")),
        }
        self.registry.reload_providers();
        Ok(Value::Null)
    }
}
