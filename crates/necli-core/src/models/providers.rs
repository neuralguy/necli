use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Describe prompt-cache support
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Serialize, Deserialize)]
pub enum PromptCacheCapability {
    #[default]
    #[serde(rename = "none")]
    None,
    #[serde(rename = "explicit")]
    Explicit,
}

impl PromptCacheCapability {
    pub const NONE: Self = Self::None;
    pub const EXPLICIT: Self = Self::Explicit;
    pub const fn as_str(self) -> &'static str {
        self.value()
    }
    pub const fn value(self) -> &'static str {
        match self {
            Self::None => "none",
            Self::Explicit => "explicit",
        }
    }
}

impl std::str::FromStr for PromptCacheCapability {
    type Err = String;
    fn from_str(value: &str) -> Result<Self, String> {
        match value {
            "none" => Ok(Self::None),
            "explicit" => Ok(Self::Explicit),
            _ => Err(format!("{value:?} is not a valid PromptCacheCapability")),
        }
    }
}
impl std::fmt::Display for PromptCacheCapability {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.value())
    }
}

/// Describe provider-wide features
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ProviderCapabilities {
    pub auth_kind: String,
    pub model_discovery: bool,
    pub usage_reporting: bool,
    pub configurable: bool,
    pub composite: bool,
    pub prompt_cache: PromptCacheCapability,
    pub streaming: bool,
    pub native_tools: bool,
}

impl Default for ProviderCapabilities {
    fn default() -> Self {
        Self {
            auth_kind: "none".into(),
            model_discovery: Default::default(),
            usage_reporting: Default::default(),
            configurable: true,
            composite: Default::default(),
            prompt_cache: PromptCacheCapability::NONE,
            streaming: true,
            native_tools: true,
        }
    }
}

/// Describe model features
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ModelCapabilities {
    pub persistent_clock: bool,
    pub prompt_cache: PromptCacheCapability,
    pub streaming: bool,
    pub native_tools: bool,
}

impl Default for ModelCapabilities {
    fn default() -> Self {
        Self {
            persistent_clock: false,
            prompt_cache: PromptCacheCapability::NONE,
            streaming: true,
            native_tools: true,
        }
    }
}

/// Identify a provider implementation
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ProviderDescriptor {
    pub id: String,
    pub name: String,
    pub capabilities: ProviderCapabilities,
    pub templates: Vec<ProviderTemplate>,
}

/// Describe a provider operation available to a user
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ProviderAction {
    pub id: String,
    pub label: String,
    pub enabled: bool,
}

impl Default for ProviderAction {
    fn default() -> Self {
        Self {
            id: Default::default(),
            label: Default::default(),
            enabled: true,
        }
    }
}

/// Describe a provider setup template
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ProviderTemplate {
    pub id: String,
    pub name: String,
    pub provider_type: String,
    pub api_format: String,
    pub base_url: String,
    pub capabilities: ProviderCapabilities,
    pub defaults: JsonMap,
    pub format_label_key: String,
    pub format_hint_key: String,
    pub onboarding_order: Option<i64>,
}

/// Carry a provider configuration update
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ProviderCommand {
    pub provider_id: String,
    pub values: JsonMap,
    pub action: String,
}

impl Default for ProviderCommand {
    fn default() -> Self {
        Self {
            provider_id: Default::default(),
            values: Default::default(),
            action: "update".into(),
        }
    }
}

/// Describe an authentication flow
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct AuthFlow {
    pub provider_id: String,
    pub authenticated: bool,
    pub status: String,
    pub details: JsonMap,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LimitResetOutcome {
    Reset,
    NothingToReset,
    NoCredit,
    AlreadyRedeemed,
}

/// Carry current provider usage
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct UsageSnapshot {
    pub provider_id: String,
    pub values: JsonMap,
}

/// Describe a configured provider without exposing implementation objects
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ProviderView {
    pub descriptor: ProviderDescriptor,
    pub enabled: bool,
    pub base_url: String,
    pub models: Vec<ModelConfigurationView>,
    pub default_model: String,
    pub streaming: bool,
    pub prompt_cache: bool,
    pub prompt_cache_default: bool,
    pub authenticated: bool,
    pub status: String,
    pub actions: Vec<ProviderAction>,
    pub configuration: JsonMap,
}

/// Describe a model available through a provider
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelConfigurationView {
    pub provider_id: String,
    pub model_id: String,
    pub display_name: String,
    pub context_window: i64,
    pub input_price: f64,
    pub output_price: f64,
}

impl ProviderCapabilities {
    pub fn accepts_api_key_override(&self) -> bool {
        self.auth_kind == "api_key"
    }
}
impl ProviderTemplate {
    pub fn changes_format_from(&self, configuration: &JsonMap) -> bool {
        configuration.get("api_format").and_then(|v| v.as_str()) != Some(self.api_format.as_str())
    }
}
impl ProviderCommand {
    pub fn deletes_active_provider(&self, active_provider_id: &str) -> bool {
        self.action == "remove" && self.provider_id == active_provider_id
    }
}
impl ProviderView {
    pub fn can_refresh_authenticated_usage(&self) -> bool {
        self.descriptor.capabilities.auth_kind == "oauth" && self.authenticated
    }
}
