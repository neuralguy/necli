use crate::models::primitives::JsonMap;
use crate::models::primitives::JsonValue;
use crate::models::providers::AuthFlow;
use crate::models::providers::LimitResetOutcome;
use crate::models::providers::ModelConfigurationView;
use crate::models::providers::ProviderCommand;
use crate::models::providers::ProviderTemplate;
use crate::models::providers::ProviderView;
use crate::models::providers::UsageSnapshot;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

/// Defines provider read, management, authentication, discovery, and usage operations
pub trait ProviderAdminPort: Send + Sync {
    /// Return all configured provider views
    fn list_providers(&self) -> Vec<ProviderView>;
    /// Return one configured provider view
    fn get_provider(&self, provider_id: &str) -> Option<ProviderView>;
    /// Selection distinguishes a missing provider from an invalid saved profile.
    /// Existing read-only adapters without a fallible lookup remain compatible.
    fn try_get_provider(&self, provider_id: &str) -> Result<Option<ProviderView>, String> {
        Ok(self.get_provider(provider_id))
    }
    /// Apply provider configuration changes
    fn update_provider(&self, command: ProviderCommand) -> Result<ProviderView, String>;
    /// Remove one provider configuration
    fn remove_provider(&self, provider_id: &str) -> Result<bool, String>;
    /// Replace provider credentials
    fn set_credentials(&self, provider_id: &str, credentials: Vec<JsonMap>) -> Result<(), String>;
    /// Return provider authentication status
    fn get_auth_flow(&self, provider_id: &str) -> AuthFlow;
    /// Discover available provider models
    fn discover_models(&self, provider_id: &str) -> Result<Vec<ModelConfigurationView>, String>;
    /// Return provider usage information
    fn get_usage(&self, provider_id: &str) -> UsageSnapshot;
    /// Set provider prompt-cache behavior
    fn set_prompt_cache(&self, provider_id: &str, enabled: bool) -> Result<bool, String>;
    /// Set provider streaming behavior
    fn set_streaming(&self, provider_id: &str, enabled: bool) -> Result<bool, String>;
    /// Execute a neutral provider management command
    fn execute(&self, command: ProviderCommand) -> Result<JsonValue, String>;
    /// Return provider setup templates
    fn templates(&self) -> Vec<ProviderTemplate>;
    /// Return neutral provider credential records
    fn credentials(&self, provider_id: &str) -> Vec<JsonMap>;
    /// Authenticate a provider using its configured flow
    fn authenticate<'a>(
        &'a self,
        provider_id: &'a str,
        options: JsonMap,
    ) -> Pin<Box<dyn Future<Output = Result<AuthFlow, String>> + Send + 'a>>;
    /// Disconnect provider authentication
    fn disconnect(&self, provider_id: &str) -> Result<AuthFlow, String>;
    /// Synchronize discovered models and preserve configured defaults
    /// Defaults: replace=False
    fn sync_models(&self, provider_id: &str, replace: bool) -> Result<JsonMap, String>;
    /// Refresh provider usage information
    /// Defaults: force=False
    fn refresh_usage<'a>(
        &'a self,
        provider_id: &'a str,
        force: bool,
    ) -> Pin<Box<dyn Future<Output = Result<UsageSnapshot, String>> + Send + 'a>>;
    fn available_resets<'a>(
        &'a self,
        _provider_id: &'a str,
    ) -> Pin<Box<dyn Future<Output = Result<u64, String>> + Send + 'a>> {
        Box::pin(async { Ok(0) })
    }
    fn reset_limits<'a>(
        &'a self,
        _provider_id: &'a str,
    ) -> Pin<Box<dyn Future<Output = Result<LimitResetOutcome, String>> + Send + 'a>> {
        Box::pin(async { Err("Limit resets are not supported".into()) })
    }
    /// Subscribe to provider usage updates
    fn subscribe_usage(
        &self,
        provider_id: &str,
        listener: Arc<dyn Fn(UsageSnapshot) + Send + Sync>,
    ) -> Arc<dyn Fn() + Send + Sync>;
    /// Schedule provider usage refresh
    /// Defaults: force=False
    fn schedule_usage_refresh(&self, provider_id: &str, force: bool);
    /// Resolve a model query to configured provider and model identity
    fn resolve_model(&self, query: &str) -> Option<(String, String)>;
    /// Return configured composite model routes
    fn routers(&self) -> Vec<JsonMap>;
}
