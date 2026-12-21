use crate::core::{
    models::{
        primitives::JsonMap,
        providers::{
            AuthFlow, LimitResetOutcome, ModelConfigurationView, ProviderCapabilities,
            ProviderCommand, ProviderTemplate, ProviderView, UsageSnapshot,
        },
    },
    ports::providers::ProviderAdminPort,
};
use serde_json::{json, Value};
use std::sync::Arc;

#[derive(Clone)]
pub struct ProviderService {
    pub(crate) admin: Arc<dyn ProviderAdminPort>,
}
impl ProviderService {
    pub fn new(admin: Arc<dyn ProviderAdminPort>) -> Self {
        Self { admin }
    }
    pub fn list_providers(&self) -> Vec<ProviderView> {
        self.admin.list_providers()
    }
    pub fn get_provider(&self, provider_id: &str) -> Option<ProviderView> {
        self.admin.get_provider(provider_id)
    }
    pub fn try_get_provider(&self, provider_id: &str) -> Result<Option<ProviderView>, String> {
        self.admin.try_get_provider(provider_id)
    }
    pub fn capabilities(&self, provider_id: &str) -> Option<ProviderCapabilities> {
        self.admin
            .get_provider(provider_id)
            .map(|p| p.descriptor.capabilities)
    }
    pub fn update_provider(&self, command: ProviderCommand) -> Result<ProviderView, String> {
        self.admin.update_provider(command)
    }
    pub fn remove_provider(&self, provider_id: &str) -> Result<bool, String> {
        self.admin.remove_provider(provider_id)
    }
    pub fn set_credentials(
        &self,
        provider_id: &str,
        credentials: Vec<JsonMap>,
    ) -> Result<(), String> {
        self.admin.set_credentials(provider_id, credentials)
    }
    pub fn get_auth_flow(&self, provider_id: &str) -> AuthFlow {
        self.admin.get_auth_flow(provider_id)
    }
    pub fn discover_models(
        &self,
        provider_id: &str,
    ) -> Result<Vec<ModelConfigurationView>, String> {
        self.admin.discover_models(provider_id)
    }
    pub fn set_prompt_cache(&self, provider_id: &str, enabled: bool) -> Result<bool, String> {
        self.admin.set_prompt_cache(provider_id, enabled)
    }
    pub fn set_streaming(&self, provider_id: &str, enabled: bool) -> Result<bool, String> {
        self.admin.set_streaming(provider_id, enabled)
    }

    pub fn create_custom_provider(
        &self,
        name: &str,
        template_id: &str,
        base_url: &str,
        api_key: Option<&str>,
    ) -> Result<ProviderView, String> {
        let base_id: String = name
            .to_lowercase()
            .replace(' ', "_")
            .chars()
            .filter(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '_' | '-'))
            .take(40)
            .collect();
        let base_id = if base_id.is_empty() {
            "custom"
        } else {
            &base_id
        };
        let mut provider_id = base_id.to_owned();
        let mut suffix = 2;
        while provider_id == "routers" || self.admin.get_provider(&provider_id).is_some() {
            provider_id = format!("{base_id}-{suffix}");
            suffix += 1;
        }
        let mut values = json!({"template_id":template_id, "name":name, "base_url":base_url})
            .as_object()
            .unwrap()
            .clone();
        if let Some(key) = api_key {
            values.insert("api_key".into(), key.into());
            values.insert("requires_auth".into(), (!key.is_empty()).into());
        }
        let view = self.admin.execute(ProviderCommand {
            provider_id,
            action: "template_create".into(),
            values,
        })?;
        serde_json::from_value(view).map_err(|e| e.to_string())
    }
    pub fn execute(&self, command: ProviderCommand) -> Result<Value, String> {
        self.admin.execute(command)
    }
    pub fn templates(&self) -> Vec<ProviderTemplate> {
        self.admin.templates()
    }
    pub fn credentials(&self, provider_id: &str) -> Vec<JsonMap> {
        self.admin.credentials(provider_id)
    }
    pub async fn authenticate(
        &self,
        provider_id: &str,
        options: JsonMap,
    ) -> Result<AuthFlow, String> {
        self.admin.authenticate(provider_id, options).await
    }
    pub fn disconnect(&self, provider_id: &str) -> Result<AuthFlow, String> {
        self.admin.disconnect(provider_id)
    }
    pub fn sync_models(&self, provider_id: &str, replace: bool) -> Result<JsonMap, String> {
        self.admin.sync_models(provider_id, replace)
    }
    pub fn usage(&self, provider_id: &str) -> UsageSnapshot {
        self.admin.get_usage(provider_id)
    }
    pub async fn refresh_usage(
        &self,
        provider_id: &str,
        force: bool,
    ) -> Result<UsageSnapshot, String> {
        self.admin.refresh_usage(provider_id, force).await
    }
    pub async fn available_resets(&self, provider_id: &str) -> Result<u64, String> {
        self.admin.available_resets(provider_id).await
    }
    pub async fn reset_limits(&self, provider_id: &str) -> Result<LimitResetOutcome, String> {
        self.admin.reset_limits(provider_id).await
    }
    pub fn subscribe_usage(
        &self,
        provider_id: &str,
        listener: Arc<dyn Fn(UsageSnapshot) + Send + Sync>,
    ) -> Arc<dyn Fn() + Send + Sync> {
        self.admin.subscribe_usage(provider_id, listener)
    }
    pub fn schedule_usage_refresh(&self, provider_id: &str, force: bool) {
        self.admin.schedule_usage_refresh(provider_id, force)
    }
    pub fn resolve_model(&self, query: &str) -> Option<(String, String)> {
        self.admin.resolve_model(query)
    }
    pub fn routers(&self) -> Vec<JsonMap> {
        self.admin.routers()
    }
}
