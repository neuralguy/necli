use super::super::persistence::settings_store as settings;
use crate::core::{models::primitives::JsonMap, ports::settings::SettingsPort};
use parking_lot::RwLock;
use serde_json::Value;

fn _invocation_setting(key: &str) -> bool {
    matches!(
        key,
        "active_api"
            | "active_api_model"
            | "model"
            | "active_user_prompt"
            | "user_prompt_enabled"
            | "temperature"
            | "max_tokens"
            | "reasoning_effort"
            | "pro"
            | "fast"
            | "thinking"
            | "stream_idle_timeout"
            | "disabled_tools"
            | "background_autoresume"
            | "notifications_enabled"
            | "language"
            | "keybinds"
            | "telegram_enabled"
            | "telegram_silent_mode"
            | "telegram_silent_tool_dump"
            | "telegram_show_thinking"
            | "telegram_assistant_header"
            | "telegram_tool_io"
            | "telegram_approve"
    ) || ["autoprune_", "helper_", "image_", "mentor_"]
        .iter()
        .any(|prefix| key.starts_with(prefix))
}

#[derive(Default)]
pub struct SettingsAdapter {
    overrides: JsonMap,
    active: Option<RwLock<JsonMap>>,
}

impl SettingsAdapter {
    pub fn new(overrides: Option<JsonMap>) -> Self {
        Self {
            overrides: overrides.unwrap_or_default(),
            active: None,
        }
    }

    pub fn for_invocation(overrides: Option<JsonMap>) -> Self {
        let mut adapter = Self::new(overrides);
        adapter.active = Some(RwLock::new(
            settings::snapshot()
                .into_iter()
                .filter(|(k, _)| _invocation_setting(k))
                .collect(),
        ));
        adapter
    }

    pub fn get(&self, key: &str, default: Value) -> Value {
        if let Some(value) = self.overrides.get(key) {
            return value.clone();
        }
        if let Some(active) = &self.active {
            if _invocation_setting(key) {
                return settings::read_value(&active.read(), key, default);
            }
        }
        settings::get(key, default)
    }

    pub fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        self.set_values(JsonMap::from_iter([(key.into(), value)]))
    }

    pub fn set_values(&self, values: JsonMap) -> Result<(), String> {
        let Some(active) = &self.active else {
            return settings::commit_values(values).map_err(|e| e.to_string());
        };
        // Keep disk commits and invocation-local publication in the same
        // order, even when two tasks share this adapter.
        let updates = values
            .iter()
            .filter(|(k, _)| _invocation_setting(k))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect::<JsonMap>();
        let mut current = active.write();
        settings::commit_values(values).map_err(|e| e.to_string())?;
        current.extend(updates);
        Ok(())
    }
}

impl SettingsPort for SettingsAdapter {
    fn get(&self, key: &str, default: Value) -> Value {
        Self::get(self, key, default)
    }
    fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        Self::set_value(self, key, value)
    }
    fn set_values(&self, values: JsonMap) -> Result<(), String> {
        Self::set_values(self, values)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn overrides_bypass_type_filter_and_invocation_snapshot_is_isolated() {
        let adapter = SettingsAdapter {
            overrides: json!({"model":88}).as_object().unwrap().clone(),
            active: Some(RwLock::new(
                json!({"model":"unused","fast":true,"max_tokens":"invalid"})
                    .as_object()
                    .unwrap()
                    .clone(),
            )),
        };
        assert_eq!(adapter.get("model", json!("x")), 88);
        assert_eq!(adapter.get("fast", json!(false)), true);
        assert_eq!(adapter.get("max_tokens", json!(44)), 44);
        assert!(_invocation_setting("mentor_another_option"));
        assert!(!_invocation_setting("proxy"));
    }
}
