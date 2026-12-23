use super::{base::Provider, config::ApiConfiguration};
use crate::core::models::{
    primitives::JsonMap,
    provider_definitions::ApiProviderDefinition,
    providers::{LimitResetOutcome, ProviderTemplate},
};
use futures::future::BoxFuture;
use parking_lot::RwLock;
use serde_json::Value;
use std::sync::Arc;

pub type Factory = Arc<
    dyn Fn(
            &ApiProviderDefinition,
            &str,
            Arc<ApiConfiguration>,
            &JsonMap,
        ) -> Result<Box<dyn Provider>, String>
        + Send
        + Sync,
>;
pub type Lookup = Arc<dyn Fn(&str) -> JsonMap + Send + Sync>;
pub type Authenticate =
    Arc<dyn Fn(String, String, JsonMap) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;
pub type Disconnect = Arc<dyn Fn(&str) -> Result<(), String> + Send + Sync>;
pub type RefreshUsage =
    Arc<dyn Fn(String, bool, String) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;
pub type LimitRequest<T> =
    Arc<dyn Fn(String, String) -> BoxFuture<'static, Result<T, String>> + Send + Sync>;
pub type UsageListener = Arc<dyn Fn(JsonMap) + Send + Sync>;
pub type Unsubscribe = Arc<dyn Fn() + Send + Sync>;
pub type SubscribeUsage = Arc<dyn Fn(&str, UsageListener) -> Unsubscribe + Send + Sync>;
pub type ScheduleUsage = Arc<dyn Fn(&str, bool, &str) + Send + Sync>;
pub type Discovery = Arc<
    dyn Fn(ApiProviderDefinition) -> BoxFuture<'static, Result<Vec<Value>, String>> + Send + Sync,
>;
pub type DiscoveryAvailable = Arc<dyn Fn(&ApiProviderDefinition) -> bool + Send + Sync>;
pub type SyncPrices = Arc<dyn Fn(&ApiProviderDefinition, &Value) -> (f64, f64) + Send + Sync>;
pub type AfterSync =
    Arc<dyn Fn(&ApiProviderDefinition, &[Value]) -> Result<(), String> + Send + Sync>;

/// A plugin owns its transport factory and all optional provider hooks.
#[derive(Clone)]
pub struct ProviderPlugin {
    pub provider_types: Vec<String>,
    pub api_formats: Vec<String>,
    pub factory: Factory,
    pub auth_kind: String,
    pub authenticated: Option<Lookup>,
    pub usage: Option<Lookup>,
    pub prompt_cache_default: bool,
    pub authenticate: Option<Authenticate>,
    pub disconnect: Option<Disconnect>,
    pub refresh_usage: Option<RefreshUsage>,
    pub available_resets: Option<LimitRequest<u64>>,
    pub reset_limits: Option<LimitRequest<LimitResetOutcome>>,
    pub subscribe_usage: Option<SubscribeUsage>,
    pub schedule_usage_refresh: Option<ScheduleUsage>,
    pub configurable: bool,
    pub composite: bool,
    pub templates: Vec<ProviderTemplate>,
    pub discovery: Option<Discovery>,
    pub discovery_available: Option<DiscoveryAvailable>,
    pub sync_prices: Option<SyncPrices>,
    pub after_sync: Option<AfterSync>,
}
impl ProviderPlugin {
    pub fn new(provider_types: &[&str], api_formats: &[&str], factory: Factory) -> Self {
        Self {
            provider_types: provider_types.iter().map(|s| s.to_string()).collect(),
            api_formats: api_formats.iter().map(|s| s.to_string()).collect(),
            factory,
            auth_kind: "api_key".into(),
            authenticated: None,
            usage: None,
            prompt_cache_default: false,
            authenticate: None,
            disconnect: None,
            refresh_usage: None,
            available_resets: None,
            reset_limits: None,
            subscribe_usage: None,
            schedule_usage_refresh: None,
            configurable: true,
            composite: false,
            templates: vec![],
            discovery: None,
            discovery_available: None,
            sync_prices: None,
            after_sync: None,
        }
    }
    pub fn supports_discovery(&self, definition: &ApiProviderDefinition) -> bool {
        self.discovery.is_some()
            && self
                .discovery_available
                .as_ref()
                .is_none_or(|check| check(definition))
    }
}
#[derive(Default)]
pub struct ProviderPluginRegistry {
    plugins: RwLock<Vec<Arc<ProviderPlugin>>>,
}
impl ProviderPluginRegistry {
    pub fn new(plugins: Vec<ProviderPlugin>) -> Self {
        Self {
            plugins: RwLock::new(plugins.into_iter().map(Arc::new).collect()),
        }
    }
    pub fn register(&self, plugin: ProviderPlugin) {
        self.plugins.write().push(Arc::new(plugin));
    }
    pub fn get(&self, definition: &ApiProviderDefinition) -> Result<Arc<ProviderPlugin>, String> {
        let kind = definition.r#type.to_lowercase();
        let format = definition.api_format.to_lowercase();
        let plugins = self.plugins.read();
        plugins
            .iter()
            .rev()
            .find(|p| p.provider_types.contains(&kind))
            .or_else(|| {
                plugins
                    .iter()
                    .rev()
                    .find(|p| p.api_formats.contains(&format))
            })
            .or_else(|| {
                plugins
                    .iter()
                    .rev()
                    .find(|p| p.provider_types.is_empty() && p.api_formats.is_empty())
            })
            .cloned()
            .ok_or_else(|| {
                format!(
                    "No provider plugin for {}/{}",
                    definition.r#type, definition.api_format
                )
            })
    }
    pub fn templates(&self) -> Vec<ProviderTemplate> {
        self.plugins
            .read()
            .iter()
            .flat_map(|p| p.templates.iter().cloned())
            .collect()
    }
}
