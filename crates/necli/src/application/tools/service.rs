use crate::core::{
    models::primitives::JsonMap,
    ports::{settings::SettingsPort, tools::ToolCatalog},
};
use serde_json::json;
use std::{collections::BTreeSet, sync::Arc};

#[derive(Clone)]
pub struct ToolService {
    pub catalog: Arc<dyn ToolCatalog>,
    pub settings: Arc<dyn SettingsPort>,
}
impl ToolService {
    pub fn new(catalog: Arc<dyn ToolCatalog>, settings: Arc<dyn SettingsPort>) -> Self {
        Self { catalog, settings }
    }
    fn disabled(&self) -> BTreeSet<String> {
        self.settings
            .get("disabled_tools", json!([]))
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|v| v.as_str().map(str::to_owned))
            .collect()
    }
    pub fn list_tools(&self, configurable_only: bool) -> Vec<JsonMap> {
        let disabled = self.disabled();
        let mut descriptors = self.catalog.all_descriptors();
        descriptors.sort_by(|a, b| a.name.cmp(&b.name));
        descriptors
            .into_iter()
            .filter(|d| !configurable_only || !d.policy.always_enabled)
            .map(|d| {
                let description = d
                    .description
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                json!({
                    "name": d.name,
                    "description": description.split(". ").next().unwrap_or_default(),
                    "enabled": d.policy.always_enabled || !disabled.contains(&d.name)
                })
                .as_object()
                .unwrap()
                .clone()
            })
            .collect()
    }
    pub fn is_enabled(&self, name: &str) -> bool {
        let Some(descriptor) = self.catalog.get(name) else {
            return false;
        };
        let disabled = self.disabled();
        descriptor.policy.always_enabled || !disabled.contains(name)
    }
    pub fn set_enabled(&self, name: &str, enabled: bool) -> Result<(), String> {
        let mut disabled = self.disabled();
        let descriptor = self.catalog.get(name);
        if enabled || descriptor.is_some_and(|d| d.policy.always_enabled) {
            disabled.remove(name);
        } else {
            disabled.insert(name.into());
        }
        self.settings.set_value("disabled_tools", json!(disabled))
    }
}
