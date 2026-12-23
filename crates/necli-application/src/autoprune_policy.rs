use crate::core::{
    model_mapper::{value_text, truthy},
    models::providers::{ModelCapabilities, PromptCacheCapability},
    ports::settings::SettingsPort,
};
use serde_json::Value;
use std::sync::Arc;

pub struct AutoprunePolicy {
    settings: Arc<dyn SettingsPort>,
}
impl AutoprunePolicy {
    pub const PROFILES: [&'static str; 2] = ["all", "no_cache"];
    pub fn new(settings: Arc<dyn SettingsPort>) -> Self {
        Self { settings }
    }
    pub fn read(&self, key: &str, default: Value) -> Value {
        self.settings.get(key, default)
    }
    pub fn enabled(&self) -> bool {
        truthy(&self.read("autoprune_enabled", true.into()))
    }
    pub fn feature_profile(&self, key: &str) -> String {
        let value = value_text(&self.read(
            &format!("{key}_mode"),
            self.read("autoprune_mode", "all".into()),
        ))
        .to_lowercase();
        if Self::PROFILES.contains(&value.as_str()) {
            value
        } else {
            "all".into()
        }
    }
    pub fn applies(&self, key: &str, capabilities: Option<&ModelCapabilities>) -> bool {
        if !self.enabled() || capabilities.is_none() {
            return false;
        }
        self.feature_profile(key) == "all"
            || capabilities.unwrap().prompt_cache == PromptCacheCapability::NONE
    }
    pub fn profile_get(&self, profile: &str, key: &str, default: Value) -> Result<Value, String> {
        if !Self::PROFILES.contains(&profile) {
            return Err(format!("unknown autoprune profile: {profile}"));
        }
        let profile_key = format!(
            "autoprune_{profile}_{}",
            key.strip_prefix("autoprune_").unwrap_or(key)
        );
        let value = self.read(&profile_key, Value::Null);
        Ok(if value.is_null() {
            self.read(key, default)
        } else {
            value
        })
    }
}
