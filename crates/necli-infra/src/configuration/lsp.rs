use super::{
    paths::BASE_DIR,
    server_store::{ServerSettings, ServerStore},
};
use crate::core::{model_mapper::truthy, models::primitives::JsonMap};
use serde_json::{json, Value};
use std::{path::PathBuf, sync::LazyLock};

pub static LSP_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("lsp_servers.json"));
static STORE: LazyLock<ServerStore> =
    LazyLock::new(|| ServerStore::new(LSP_FILE.clone(), defaults));

pub static DEFAULT_SERVERS: LazyLock<Vec<Value>> = LazyLock::new(|| {
    json!([
        {
            "id": "pyright",
            "command": "pyright-langserver",
            "args": [
                "--stdio"
            ],
            "languages": [
                "python"
            ],
            "extensions": [
                ".py",
                ".pyi"
            ],
            "root_markers": [
                "pyproject.toml",
                "setup.py",
                "setup.cfg",
                ".git"
            ],
            "enabled": true,
            "settings": {
                "python": {
                    "analysis": {
                        "diagnosticMode": "openFilesOnly",
                        "useLibraryCodeForTypes": true,
                        "typeCheckingMode": "basic",
                        "autoSearchPaths": true
                    }
                }
            }
        },
        {
            "id": "ts",
            "command": "typescript-language-server",
            "args": [
                "--stdio"
            ],
            "languages": [
                "typescript",
                "javascript",
                "typescriptreact",
                "javascriptreact"
            ],
            "extensions": [
                ".ts",
                ".tsx",
                ".js",
                ".jsx",
                ".mjs",
                ".cjs"
            ],
            "root_markers": [
                "package.json",
                "tsconfig.json",
                ".git"
            ],
            "enabled": true
        },
        {
            "id": "gopls",
            "command": "gopls",
            "args": [],
            "languages": [
                "go"
            ],
            "extensions": [
                ".go"
            ],
            "root_markers": [
                "go.mod",
                ".git"
            ],
            "enabled": true
        },
        {
            "id": "rust-analyzer",
            "command": "rust-analyzer",
            "args": [],
            "languages": [
                "rust"
            ],
            "extensions": [
                ".rs"
            ],
            "root_markers": [
                "Cargo.toml",
                ".git"
            ],
            "enabled": true
        }
    ]
    )
    .as_array()
    .unwrap()
    .clone()
});
fn defaults() -> ServerSettings {
    ServerSettings {
        servers: DEFAULT_SERVERS
            .iter()
            .filter_map(Value::as_object)
            .cloned()
            .collect(),
        ..ServerSettings::default()
    }
}

pub fn list_servers() -> Vec<JsonMap> {
    STORE.snapshot().servers
}

pub fn remove_server(server_id: &str) -> Result<bool, String> {
    STORE.remove(server_id).map_err(|e| e.to_string())
}

pub fn set_enabled(server_id: &str, enabled: bool) -> Result<bool, String> {
    STORE
        .set_enabled(server_id, enabled)
        .map_err(|e| e.to_string())
}

pub fn get_auto_diagnostics() -> bool {
    STORE
        .snapshot()
        .extra
        .get("auto_diagnostics")
        .is_none_or(truthy)
}

pub fn set_auto_diagnostics(enabled: bool) -> Result<(), String> {
    STORE
        .edit(|settings| {
            settings
                .extra
                .insert("auto_diagnostics".into(), Value::Bool(enabled));
            true
        })
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_defaults_and_schema_checks() {
        assert_eq!(DEFAULT_SERVERS.len(), 4);
        assert_eq!(
            DEFAULT_SERVERS[0]["settings"]["python"]["analysis"]["diagnosticMode"],
            "openFilesOnly"
        );
        assert_eq!(DEFAULT_SERVERS[3]["id"], "rust-analyzer");
        for bad in [
            json!([]),
            json!({"servers":"wrong"}),
            json!({"servers":[0]}),
        ] {
            assert!(serde_json::from_value::<ServerSettings>(bad).is_err());
        }
    }
}
/// Zero-sized adapter for the module-level configuration functions.
#[derive(Clone, Copy, Debug, Default)]
pub struct LspConfig;
impl crate::application::integrations::service::ServerConfig for LspConfig {
    type Error = String;
    fn list_servers(&self) -> Result<Vec<JsonMap>, String> {
        Ok(list_servers())
    }
    fn remove_server(&mut self, server_id: &str) -> Result<bool, String> {
        remove_server(server_id)
    }
    fn set_enabled(&mut self, server_id: &str, enabled: bool) -> Result<bool, String> {
        set_enabled(server_id, enabled)
    }
}
impl crate::application::integrations::service::LspConfig for LspConfig {
    fn get_auto_diagnostics(&self) -> Result<bool, String> {
        Ok(get_auto_diagnostics())
    }
    fn set_auto_diagnostics(&mut self, enabled: bool) -> Result<(), String> {
        set_auto_diagnostics(enabled)
    }
}
