use super::{
    base::{array, map, Provider},
    config::{normalize_base_url, string, ApiConfiguration},
    model_catalog::{get_pricing, normalize_model_name},
    provider_plugins::ProviderPluginRegistry,
};
use crate::core::{
    model_mapper::{json_dumps, string_repr, truthy},
    models::{
        constants::DEFAULT_CONTEXT_LIMIT,
        primitives::JsonMap,
        provider_definitions::{
            ApiModelInfo, ApiProviderDefinition, API_FORMAT_WIRING, SUPPORTED_API_FORMATS,
        },
    },
    ports::settings::SettingsPort,
};
use indexmap::IndexMap;
use parking_lot::ReentrantMutex;
use serde_json::{json, Value};
use std::{cell::RefCell, collections::HashMap, fs, path::PathBuf, sync::Arc};

const OPENAI_TYPE_ALIASES: [&str; 4] = ["openai_compatible", "openai", "custom", ""];
pub fn _normalize_provider_wire(
    plugins: &ProviderPluginRegistry,
    provider_type: &str,
    api_format: &str,
    base_url: &str,
) -> Result<(String, String, String), String> {
    let mut kind = provider_type.trim().to_lowercase();
    let mut format = api_format.trim().to_lowercase();
    let mut url = base_url.to_owned();
    if matches!(kind.as_str(), "chatgpt" | "router") {
        if format.is_empty() {
            format = "openai".into();
        }
        return Ok((kind, format, url));
    }
    if !OPENAI_TYPE_ALIASES.contains(&kind.as_str())
        && !matches!(kind.as_str(), "anthropic" | "google")
    {
        let definition = ApiProviderDefinition {
            r#type: kind.clone(),
            api_format: format.clone(),
            base_url: url.clone(),
            ..Default::default()
        };
        if plugins.get(&definition)?.provider_types.contains(&kind) {
            return Ok((kind, format, url));
        }
    }
    if kind == "google" {
        log::warn!("Provider type 'google' is retired, migrating to OpenAI-compatible. Use base_url https://generativelanguage.googleapis.com/v1beta/openai/ for Gemini");
        if url.contains("generativelanguage.googleapis.com") {
            url = "https://generativelanguage.googleapis.com/v1beta/openai/".into();
        }
        return Ok(("openai_compatible".into(), "openai".into(), url));
    }
    if !SUPPORTED_API_FORMATS.contains(&format.as_str()) {
        if kind == "anthropic" {
            format = "anthropic".into();
        } else {
            if !OPENAI_TYPE_ALIASES.contains(&kind.as_str()) {
                log::warn!("Unknown provider type {provider_type:?}, using OpenAI-compatible");
                kind.clear();
            }
            format = "openai".into();
        }
    }
    let canonical = API_FORMAT_WIRING[format.as_str()]["type"];
    let compatible = kind.is_empty()
        || kind == canonical
        || (format == "openai" && OPENAI_TYPE_ALIASES.contains(&kind.as_str()));
    if !compatible {
        log::warn!("Provider type {provider_type:?} conflicts with api_format {format:?}, using {format:?}");
    }
    Ok((canonical.into(), format, url))
}
pub fn _parse_model(raw: &Value, provider_type: &str) -> Result<ApiModelInfo, String> {
    let id = raw["id"].as_str().ok_or("missing 'id'")?;
    let display = raw["display_name"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| normalize_model_name(id));
    let mut input = raw["input_price"].as_f64().unwrap_or_default();
    let mut output = raw["output_price"].as_f64().unwrap_or_default();
    if provider_type == "chatgpt" && input == 0. && output == 0. {
        (input, output) = get_pricing(id, &[]);
    }
    Ok(ApiModelInfo {
        id: id.into(),
        display_name: display,
        context_window: raw["context_window"]
            .as_i64()
            .unwrap_or(DEFAULT_CONTEXT_LIMIT),
        input_price: input,
        output_price: output,
    })
}
pub fn _parse_streaming_flag(data: &Value) -> bool {
    data["streaming"].as_bool().unwrap_or(true)
}
pub fn _parse_definition(
    plugins: &ProviderPluginRegistry,
    data: &Value,
) -> Result<ApiProviderDefinition, String> {
    if !data.is_object() {
        return Err("root must be a JSON object".into());
    }
    let id = data["id"].as_str().ok_or("missing 'id'")?;
    let (kind, format, url) = _normalize_provider_wire(
        plugins,
        data["type"].as_str().unwrap_or("openai_compatible"),
        data["api_format"].as_str().unwrap_or("openai"),
        &normalize_base_url(data["base_url"].as_str().unwrap_or_default()),
    )?;
    let models = array(&data["models"])
        .iter()
        .map(|m| _parse_model(m, &kind))
        .collect::<Result<_, _>>()?;
    let headers = match data.get("default_headers") {
        None => IndexMap::new(),
        Some(v) => serde_json::from_value(v.clone()).map_err(|e| e.to_string())?,
    };
    Ok(ApiProviderDefinition {
        id: id.into(),
        name: data["name"].as_str().unwrap_or(id).into(),
        r#type: kind,
        base_url: url,
        api_format: format,
        models,
        default_model: data["default_model"].as_str().unwrap_or_default().into(),
        default_headers: headers,
        requires_auth: data.get("requires_auth").is_none_or(truthy),
        auth_header: data["auth_header"]
            .as_str()
            .unwrap_or("Authorization")
            .into(),
        auth_prefix: data["auth_prefix"].as_str().unwrap_or("Bearer").into(),
        timeout: data["timeout"].as_i64().unwrap_or(300),
        proxy: data["proxy"].as_str().unwrap_or_default().into(),
        extra: map(data["extra"].clone()),
        enabled: data.get("enabled").is_none_or(truthy),
        streaming: _parse_streaming_flag(data),
    })
}
/// Deterministically freeze JSON arguments, including arbitrary nested maps.
pub fn _freeze_cache_value(value: &Value) -> String {
    json_dumps(value, true)
}

fn provider_not_found(id: &str, available: &str) -> String {
    // KeyError with a single string argument prints repr(arg), unlike a
    // ValueError. Carry its type through the string-only gateway boundary.
    let message = format!("API provider '{id}' not found. Available: {available}");
    format!("KeyError: {}", string_repr(&message))
}

#[derive(Default)]
struct State {
    definitions: IndexMap<String, ApiProviderDefinition>,
    instances: HashMap<(String, String, String), Arc<dyn Provider>>,
    loaded: bool,
}
pub struct ProviderRegistry {
    configuration: Arc<ApiConfiguration>,
    plugins: Arc<ProviderPluginRegistry>,
    settings: Arc<dyn SettingsPort>,
    definitions_directory: PathBuf,
    state: ReentrantMutex<RefCell<State>>,
}
impl ProviderRegistry {
    pub fn new(
        configuration: Arc<ApiConfiguration>,
        plugins: Arc<ProviderPluginRegistry>,
        settings: Arc<dyn SettingsPort>,
        definitions_directory: impl Into<PathBuf>,
    ) -> Self {
        Self {
            configuration,
            plugins,
            settings,
            definitions_directory: definitions_directory.into(),
            state: Default::default(),
        }
    }
    pub fn load_all(&self) {
        let lock = self.state.lock();
        if lock.borrow().loaded {
            return;
        }
        let mut definitions = IndexMap::new();
        self._load_builtin_definitions(&mut definitions);
        self._load_user_configs(&mut definitions);
        self._load_routers_definition(&mut definitions);
        let mut state = lock.borrow_mut();
        state.definitions = definitions;
        state.loaded = true;
    }
    pub fn reload_providers(&self) {
        self.configuration.reset_apis_cache();
        let lock = self.state.lock();
        *lock.borrow_mut() = State::default();
        self.load_all();
    }
    pub fn invalidate_provider_instances(&self) {
        self.state.lock().borrow_mut().instances.clear();
    }
    pub fn register_ephemeral_provider(&self, definition: ApiProviderDefinition) {
        let lock = self.state.lock();
        self.load_all();
        let mut state = lock.borrow_mut();
        state.instances.retain(|(id, _, _), _| *id != definition.id);
        state.definitions.insert(definition.id.clone(), definition);
    }
    pub fn get_definition(&self, id: &str) -> Option<ApiProviderDefinition> {
        let lock = self.state.lock();
        self.load_all();
        let state = lock.borrow();
        state.definitions.get(id).cloned()
    }
    pub fn get_definitions(&self) -> IndexMap<String, ApiProviderDefinition> {
        let lock = self.state.lock();
        self.load_all();
        let state = lock.borrow();
        state.definitions.clone()
    }
    pub fn resolve_router_decision(
        &self,
        route: Option<&Value>,
    ) -> Result<(Arc<dyn Provider>, i64), String> {
        let implicit;
        let route = if let Some(route) = route {
            route
        } else {
            implicit = json!({"provider_id":self.settings.get("helper_provider","".into()),"model_id":self.settings.get("helper_model","".into())});
            &implicit
        };
        let definition = self
            .get_definition(&string(&route["provider_id"]))
            .filter(|d| d.enabled)
            .ok_or("Router decision provider is unavailable")?;
        let model = definition
            .get_model_info(&string(&route["model_id"]))
            .ok_or("Router decision model is unavailable")?;
        let provider = self.resolve_child_provider(
            &definition.id,
            &model.id,
            &map(json!({"max_tokens":128})),
        )?;
        Ok((provider, model.context_window))
    }
    pub fn resolve_child_provider(
        &self,
        id: &str,
        model: &str,
        kwargs: &JsonMap,
    ) -> Result<Arc<dyn Provider>, String> {
        let definition = self
            .get_definition(id)
            .ok_or_else(|| format!("KeyError: {}", string_repr(id)))?;
        if self.plugins.get(&definition)?.composite {
            return Err(format!(
                "ValueError: Composite provider {} cannot be a router child",
                string_repr(id)
            ));
        }
        self.get_provider(id, model, kwargs)
    }
    pub fn get_provider(
        &self,
        id: &str,
        model: &str,
        kwargs: &JsonMap,
    ) -> Result<Arc<dyn Provider>, String> {
        let key = (
            id.to_owned(),
            model.to_owned(),
            _freeze_cache_value(&Value::Object(kwargs.clone())),
        );
        let lock = self.state.lock();
        self.load_all();
        let definition = {
            let state = lock.borrow();
            let definition = state.definitions.get(id).ok_or_else(|| {
                provider_not_found(
                    id,
                    &state
                        .definitions
                        .keys()
                        .map(String::as_str)
                        .collect::<Vec<_>>()
                        .join(", "),
                )
            })?;
            if !definition.enabled {
                return Err(format!("ValueError: API provider '{id}' is disabled"));
            }
            if let Some(cached) = state.instances.get(&key) {
                return Ok(cached.clone());
            }
            definition.clone()
        };
        let instance = self._create_instance(definition, model, kwargs)?;
        lock.borrow_mut().instances.insert(key, instance.clone());
        Ok(instance)
    }
    pub fn resolve_api_model(&self, query: &str) -> Option<(String, String)> {
        let query = query.to_lowercase().trim().to_owned();
        let mut matches = Vec::new();
        for definition in self.get_definitions().into_values().filter(|d| d.enabled) {
            for model in definition.models {
                let id = model.id.to_lowercase();
                let name = model.display_name.to_lowercase();
                if id == query || name == query {
                    return Some((definition.id, model.id));
                }
                if id.contains(&query) || name.contains(&query) {
                    matches.push((definition.id.clone(), model.id));
                }
            }
        }
        if matches.len() == 1 {
            matches.pop()
        } else {
            None
        }
    }
    fn _load_builtin_definitions(&self, definitions: &mut IndexMap<String, ApiProviderDefinition>) {
        let Ok(entries) = fs::read_dir(&self.definitions_directory) else {
            return;
        };
        let mut paths = entries
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| {
                path.extension().is_some_and(|s| s == "json")
                    && !path
                        .file_name()
                        .unwrap_or_default()
                        .to_string_lossy()
                        .starts_with('_')
            })
            .collect::<Vec<_>>();
        paths.sort();
        for path in paths {
            let result = fs::read_to_string(&path)
                .map_err(|e| e.to_string())
                .and_then(|s| crate::core::json_parser::loads_file_text(&s))
                .and_then(|v| _parse_definition(&self.plugins, &v));
            match result {
                Ok(definition) => {
                    log::debug!("Loaded builtin API definition: {}", definition.id);
                    definitions.insert(definition.id.clone(), definition);
                }
                Err(e) => log::warn!(
                    "Failed to load API definition {}: {e}",
                    path.file_name().unwrap_or_default().to_string_lossy()
                ),
            }
        }
    }
    fn _load_user_configs(&self, definitions: &mut IndexMap<String, ApiProviderDefinition>) {
        for raw in self.configuration.list_api_configs() {
            if raw.get("id").is_none() {
                continue;
            }
            match _parse_definition(&self.plugins, &raw) {
                Ok(definition) => {
                    log::debug!("Loaded user API config: {}", definition.id);
                    definitions.insert(definition.id.clone(), definition);
                }
                Err(e) => log::warn!("Failed to load user API config {:?}: {e}", raw["id"]),
            }
        }
    }
    fn _load_routers_definition(&self, definitions: &mut IndexMap<String, ApiProviderDefinition>) {
        let mut models = vec![];
        for router in self.configuration.list_routers() {
            if !truthy(&router["enabled"]) || !truthy(&router["routes"]) {
                continue;
            }
            let routes = array(&router["routes"])
                .iter()
                .filter_map(|route| {
                    definitions
                        .get(route["provider_id"].as_str()?)?
                        .get_model_info(route["model_id"].as_str()?)
                })
                .collect::<Vec<_>>();
            models.push(ApiModelInfo {
                id: string(&router["id"]),
                display_name: string(&router["name"]),
                context_window: routes
                    .iter()
                    .map(|m| m.context_window)
                    .min()
                    .unwrap_or(DEFAULT_CONTEXT_LIMIT),
                input_price: routes.first().map_or(0., |m| m.input_price),
                output_price: routes.first().map_or(0., |m| m.output_price),
            });
        }
        if let Some(first) = models.first() {
            definitions.insert(
                "routers".into(),
                ApiProviderDefinition {
                    id: "routers".into(),
                    name: "routers".into(),
                    r#type: "router".into(),
                    default_model: first.id.clone(),
                    models,
                    requires_auth: false,
                    ..Default::default()
                },
            );
        } else {
            definitions.shift_remove("routers");
        }
    }
    pub fn effective_proxy(&self, d: &ApiProviderDefinition) -> String {
        if d.proxy.is_empty() {
            string(&self.settings.get("proxy", "".into()))
        } else {
            d.proxy.clone()
        }
    }
    pub fn _create_instance(
        &self,
        mut d: ApiProviderDefinition,
        model: &str,
        kwargs: &JsonMap,
    ) -> Result<Arc<dyn Provider>, String> {
        d.proxy = self.effective_proxy(&d);
        (d.r#type, d.api_format, d.base_url) =
            _normalize_provider_wire(&self.plugins, &d.r#type, &d.api_format, &d.base_url)?;
        let plugin = self.plugins.get(&d)?;
        let credentials = d
            .extra
            .get("ephemeral_credentials")
            .filter(|v| !v.is_null())
            .cloned();
        let original = d.requires_auth;
        if credentials.is_some() {
            d.requires_auth = false;
        }
        let mut instance = (plugin.factory)(&d, model, self.configuration.clone(), kwargs)?;
        if let Some(values) = credentials {
            instance.pin_credentials(array(&values).to_vec(), original);
        }
        Ok(Arc::from(instance))
    }
}

/// Build the builtin transports using only the supplied configuration and resolvers.
pub fn build_builtin_plugins(
    configuration: Arc<ApiConfiguration>,
    route_resolver: super::model_gateway::ProviderFactory,
    decision_resolver: super::router_provider::DecisionResolver,
) -> Vec<super::provider_plugins::ProviderPlugin> {
    use super::{
        anthropic::create_anthropic_provider,
        chatgpt_plugin::create_chatgpt_plugin,
        compatible_discovery::{discover_models, discovery_available, sync_prices},
        custom::create_custom_provider,
        openai::create_openai_provider,
        provider_plugins::{Discovery, ProviderPlugin},
        router::create_router_provider,
    };
    use crate::core::models::providers::{ProviderCapabilities, ProviderTemplate};
    let chatgpt = create_chatgpt_plugin(configuration.clone());
    let discovery: Discovery = Arc::new(move |definition| {
        let configuration = configuration.clone();
        Box::pin(async move { discover_models(&definition, &configuration).await })
    });
    let mut router = ProviderPlugin::new(
        &["router"],
        &[],
        Arc::new(move |d, m, c, kwargs| {
            Ok(Box::new(create_router_provider(
                d,
                m,
                route_resolver.clone(),
                decision_resolver.clone(),
                c,
                kwargs,
            )?))
        }),
    );
    router.auth_kind = "none".into();
    router.configurable = false;
    router.composite = true;
    let mut openai = ProviderPlugin::new(
        &OPENAI_TYPE_ALIASES,
        &["openai"],
        Arc::new(|d, m, c, kwargs| Ok(Box::new(create_openai_provider(d, m, c, kwargs)?))),
    );
    let mut anthropic = ProviderPlugin::new(
        &["anthropic"],
        &["anthropic"],
        Arc::new(|d, m, c, kwargs| Ok(Box::new(create_anthropic_provider(d, m, c, kwargs)?))),
    );
    let mut custom = ProviderPlugin::new(
        &[],
        &[],
        Arc::new(|d, m, c, kwargs| Ok(Box::new(create_custom_provider(d, m, c, kwargs)?))),
    );
    for plugin in [&mut openai, &mut anthropic, &mut custom] {
        plugin.discovery = Some(discovery.clone());
        plugin.discovery_available = Some(Arc::new(discovery_available));
        plugin.sync_prices = Some(Arc::new(sync_prices));
    }
    openai.templates = [
        ("openai", "OpenAI", "https://api.openai.com/v1", Some(1)),
        (
            "google",
            "Google Gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            Some(3),
        ),
        (
            "openrouter",
            "OpenRouter",
            "https://openrouter.ai/api/v1",
            Some(4),
        ),
        ("groq", "Groq", "https://api.groq.com/openai/v1", Some(5)),
        ("xai", "xAI Grok", "https://api.x.ai/v1", Some(6)),
        ("ollama", "Ollama", "http://localhost:11434/v1", Some(7)),
        ("compatible", "OpenAI-compatible", "", None),
    ]
    .into_iter()
    .map(|(id, name, base_url, onboarding_order)| {
        let mut template = ProviderTemplate {
            id: id.into(),
            name: name.into(),
            provider_type: "openai_compatible".into(),
            api_format: "openai".into(),
            base_url: base_url.into(),
            capabilities: ProviderCapabilities {
                auth_kind: if id == "ollama" { "none" } else { "api_key" }.into(),
                model_discovery: id != "google",
                ..Default::default()
            },
            onboarding_order,
            ..Default::default()
        };
        if id == "ollama" {
            template.defaults = map(json!({"requires_auth":false}));
        }
        if id == "compatible" {
            template.format_label_key = "api.type_openai".into();
            template.format_hint_key = "api.type_openai_hint".into();
        }
        template
    })
    .collect();
    anthropic.prompt_cache_default = true;
    anthropic.templates = vec![ProviderTemplate {
        id: "anthropic".into(),
        name: "Anthropic".into(),
        provider_type: "anthropic".into(),
        api_format: "anthropic".into(),
        base_url: "https://api.anthropic.com".into(),
        capabilities: ProviderCapabilities {
            auth_kind: "api_key".into(),
            model_discovery: false,
            ..Default::default()
        },
        format_label_key: "api.type_anthropic".into(),
        format_hint_key: "api.type_anthropic_hint".into(),
        onboarding_order: Some(2),
        ..Default::default()
    }];
    vec![chatgpt, router, openai, anthropic, custom]
}

#[cfg(test)]
mod lookup_tests {
    use super::*;

    #[test]
    fn no_provider_selected_is_a_quoted_key_error_at_turn_time() {
        assert_eq!(
            provider_not_found("", "openai"),
            r#"KeyError: "API provider '' not found. Available: openai""#
        );
        assert_eq!(
            provider_not_found("локальный", "openai, other"),
            r#"KeyError: "API provider 'локальный' not found. Available: openai, other""#
        );
    }
}
