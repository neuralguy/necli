use crate::core::{
    models::primitives::{JsonMap, JsonValue},
    ports::settings::SettingsPort,
};

/// Access appearance through the owning settings adapter.
pub struct UIConfig<'a> {
    settings: &'a dyn SettingsPort,
}

impl<'a> UIConfig<'a> {
    pub fn new(settings: &'a dyn SettingsPort) -> Self {
        Self { settings }
    }
    pub fn get(&self, path: &str, default: JsonValue) -> JsonValue {
        self.settings.get(path, default)
    }
    pub fn set(&self, path: &str, value: JsonValue) -> Result<(), String> {
        self.settings.set_value(path, value)
    }

    pub fn tool(&self, name: &str, category: &str) -> Result<JsonMap, String> {
        let tools = self.get("tools", JsonValue::Null);
        let tools = tools
            .as_object()
            .ok_or("tools is not an appearance object")?;
        let mut metadata = tools
            .get("_default")
            .and_then(JsonValue::as_object)
            .ok_or("missing tools._default")?
            .clone();
        metadata.insert("label".into(), title_case(&name.replace('_', " ")).into());
        if !tools.contains_key(name) {
            if let Some(extra) = self
                .get("tool_categories", JsonValue::Null)
                .get(category)
                .and_then(JsonValue::as_object)
            {
                metadata.extend(extra.clone());
            }
        }
        if let Some(extra) = tools.get(name).and_then(JsonValue::as_object) {
            metadata.extend(extra.clone());
        }
        Ok(metadata)
    }

    pub fn mcp_display(&self, server: &str, tool: &str) -> Result<JsonMap, String> {
        let mut metadata = self.tool("_mcp", "")?;
        let label = metadata
            .get("label")
            .and_then(JsonValue::as_str)
            .ok_or("missing MCP label")?
            .replace("{server}", server)
            .replace("{tool}", tool);
        metadata.insert("label".into(), label.into());
        Ok(metadata)
    }
}

fn title_case(name: &str) -> String {
    let mut previous_cased = false;
    let mut text = String::new();
    for ch in name.chars() {
        if previous_cased {
            text.extend(ch.to_lowercase());
        } else {
            text.extend(ch.to_uppercase());
        }
        previous_cased = ch.is_uppercase() || ch.is_lowercase();
    }
    text
}
