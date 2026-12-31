pub use super::persistence::settings_store::{get, set_value, BASE_DIR};
use serde_json::Value;
use std::{path::PathBuf, sync::LazyLock};

pub type ConfiguredIntegrationService<R> = parking_lot::Mutex<
    necli_application::integrations::service::IntegrationService<R, mcp::McpConfig, lsp::LspConfig>,
>;

pub static SESSIONS_DIR: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("sessions"));

pub fn get_active_api() -> String {
    get("active_api", Value::from(""))
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

pub fn get_active_api_model() -> String {
    get("active_api_model", Value::from(""))
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

pub mod _sync;
pub mod frontmatter;
pub mod paths;

pub mod autoprune;
pub mod data_cleanup;
pub mod display;
pub mod frontend;
pub mod logger;
pub mod lsp;
pub mod mcp;
pub mod permissions;
pub mod pinned;
mod server_store;
pub mod settings;
pub mod ui;
