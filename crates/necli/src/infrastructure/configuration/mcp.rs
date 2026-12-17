use super::{
    super::plugins::FilesystemPluginManager,
    paths::BASE_DIR,
    server_store::{ServerSettings, ServerStore},
};
use crate::core::{
    model_mapper::{value_text, truthy},
    models::primitives::JsonMap,
};
use serde_json::{json, Value};
use std::{path::PathBuf, sync::LazyLock};

pub static MCP_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("mcp_servers.json"));
static STORE: LazyLock<ServerStore> =
    LazyLock::new(|| ServerStore::new(MCP_FILE.clone(), ServerSettings::default));

pub fn list_servers() -> Result<Vec<JsonMap>, String> {
    let mut servers = STORE.snapshot().servers;
    servers.extend(FilesystemPluginManager::default().mcp_servers()?);
    Ok(servers)
}

pub fn remove_server(server_id: &str) -> Result<bool, String> {
    STORE.remove(server_id).map_err(|e| e.to_string())
}

pub fn set_enabled(server_id: &str, enabled: bool) -> Result<bool, String> {
    STORE
        .set_enabled(server_id, enabled)
        .map_err(|e| e.to_string())
}

pub fn get_server(server_id: &str) -> Result<Option<JsonMap>, String> {
    Ok(list_servers()?
        .into_iter()
        .find(|s| s.get("id").and_then(Value::as_str) == Some(server_id)))
}

pub fn validate_server(cfg: &JsonMap) -> Result<(), String> {
    let stdio = json!("stdio");
    let transport = cfg.get("transport").unwrap_or(&stdio);
    if transport == "stdio" {
        if !cfg.get("command").is_some_and(truthy) {
            return Err("MCP server config missing 'command'".into());
        }
    } else if transport == "http" {
        let url = cfg
            .get("url")
            .and_then(Value::as_str)
            .ok_or("MCP server needs an HTTP(S) URL")?;
        let invalid = "MCP server needs an HTTP(S) URL without credentials or a fragment";
        let endpoint = url::Url::parse(url).map_err(|_| invalid.to_string())?;
        let authority = url
            .split_once("://")
            .map(|(_, tail)| tail.split(['/', '?', '#']).next().unwrap_or_default())
            .unwrap_or_default();
        if !matches!(endpoint.scheme(), "http" | "https")
            || !endpoint.has_host()
            || authority.is_empty()
            || authority.contains('@')
            || !endpoint.username().is_empty()
            || endpoint.password().is_some()
            || endpoint.fragment().is_some_and(|s| !s.is_empty())
        {
            return Err(invalid.into());
        }
        if let Some(headers) = cfg.get("headers") {
            if !headers
                .as_object()
                .is_some_and(|h| h.values().all(Value::is_string))
            {
                return Err("MCP HTTP headers must be an object with string values".into());
            }
        }
    } else {
        return Err(format!("Unsupported MCP transport: {}", value_text(transport)));
    }
    Ok(())
}

pub fn add_server(cfg: &JsonMap) -> Result<(), String> {
    let id = cfg
        .get("id")
        .and_then(Value::as_str)
        .filter(|id| !id.trim().is_empty())
        .ok_or("server config must have 'id'")?;
    validate_server(cfg)?;
    STORE
        .edit(|settings| {
            settings
                .servers
                .retain(|server| server.get("id").and_then(Value::as_str) != Some(id));
            settings.servers.push(cfg.clone());
            true
        })
        .map(|_| ())
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requires_supported_transports_and_valid_endpoints() {
        for bad in [
            json!({}),
            json!({"transport":"ftp"}),
            json!({"transport":"http","url":"https://name:password@localhost"}),
            json!({"transport":"http","url":"https://localhost#fragment"}),
            json!({"transport":"http","url":"http://x:70000"}),
            json!({"transport":"http","url":"https://localhost","headers":{"x":22}}),
        ] {
            assert!(validate_server(bad.as_object().unwrap()).is_err());
        }
        for good in [
            json!({"command":"read"}),
            json!({"transport":"http","url":"http://localhost:9000/events","headers":{"x":"ok"}}),
        ] {
            validate_server(good.as_object().unwrap()).unwrap();
        }
    }
}
/// Zero-sized adapter for the module-level configuration functions.
#[derive(Clone, Copy, Debug, Default)]
pub struct McpConfig;
impl crate::application::integrations::service::ServerConfig for McpConfig {
    type Error = String;
    fn list_servers(&self) -> Result<Vec<JsonMap>, String> {
        list_servers()
    }
    fn remove_server(&mut self, server_id: &str) -> Result<bool, String> {
        remove_server(server_id)
    }
    fn set_enabled(&mut self, server_id: &str, enabled: bool) -> Result<bool, String> {
        set_enabled(server_id, enabled)
    }
}
impl crate::application::integrations::service::McpConfig for McpConfig {
    fn get_server(&self, server_id: &str) -> Result<Option<JsonMap>, String> {
        get_server(server_id)
    }
    fn add_server(&mut self, cfg: JsonMap) -> Result<(), String> {
        add_server(&cfg)
    }
}
