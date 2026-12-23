use super::settings::UIConfig;
use crate::core::{
    models::primitives::{JsonMap, JsonValue},
    ports::{frontend_settings::DEFAULT_COMPACT_BLOCKS, settings::SettingsPort},
};
use std::{
    cell::RefCell,
    future::Future,
    sync::{Arc, LazyLock},
};

tokio::task_local! { static TASK_SETTINGS: Arc<dyn SettingsPort>; }
thread_local! { static FRAME_SETTINGS: RefCell<Vec<Arc<dyn SettingsPort>>> = RefCell::default(); }

struct UnboundSettings;
impl SettingsPort for UnboundSettings {
    fn get(&self, _: &str, default: JsonValue) -> JsonValue {
        default
    }
    fn set_value(&self, _: &str, _: JsonValue) -> Result<(), String> {
        self.set_values(JsonMap::new())
    }
    fn set_values(&self, _: JsonMap) -> Result<(), String> {
        Err("UI settings writes require an explicitly bound invocation".into())
    }
}
static UNBOUND_SETTINGS: LazyLock<Arc<dyn SettingsPort>> =
    LazyLock::new(|| Arc::new(UnboundSettings));

pub fn current_ui_settings() -> Arc<dyn SettingsPort> {
    FRAME_SETTINGS
        .with(|contexts| contexts.borrow().last().cloned())
        .or_else(|| TASK_SETTINGS.try_with(Arc::clone).ok())
        .unwrap_or_else(|| Arc::clone(&UNBOUND_SETTINGS))
}

struct SettingsGuard;
impl Drop for SettingsGuard {
    fn drop(&mut self) {
        FRAME_SETTINGS.with(|contexts| {
            contexts.borrow_mut().pop();
        });
    }
}

pub fn use_ui_settings<T>(settings: Arc<dyn SettingsPort>, body: impl FnOnce() -> T) -> T {
    FRAME_SETTINGS.with(|contexts| contexts.borrow_mut().push(settings));
    let _guard = SettingsGuard;
    body()
}

pub async fn with_ui_settings<T>(
    settings: Arc<dyn SettingsPort>,
    body: impl Future<Output = T>,
) -> T {
    TASK_SETTINGS.scope(settings, body).await
}

pub struct LegacyRendererRead;
impl LegacyRendererRead {
    pub fn get(&self, path: &str, default: JsonValue) -> JsonValue {
        UIConfig::new(current_ui_settings().as_ref()).get(path, default)
    }
    pub fn tool(&self, name: &str, category: &str) -> Result<JsonMap, String> {
        UIConfig::new(current_ui_settings().as_ref()).tool(name, category)
    }
    pub fn mcp_display(&self, server: &str, tool: &str) -> Result<JsonMap, String> {
        UIConfig::new(current_ui_settings().as_ref()).mcp_display(server, tool)
    }
}

pub fn ui_for_render() -> LegacyRendererRead {
    LegacyRendererRead
}

pub fn is_block_full_for_render(block_name: &str, compact: bool) -> bool {
    let key = if compact {
        "display_full_blocks_compact"
    } else {
        "display_full_blocks_full"
    };
    let block = block_name.trim();
    let selected = current_ui_settings().get(key, JsonValue::Null);
    // An explicitly empty array is the user's choice, not a missing value.
    match selected.as_array() {
        Some(names) => names
            .iter()
            .filter_map(JsonValue::as_str)
            .map(str::trim)
            .any(|s| s == "*" || s == block),
        None => !compact || DEFAULT_COMPACT_BLOCKS.contains(&block),
    }
}
