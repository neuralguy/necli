//! Explicit operations for configured MCP and LSP integrations.
use serde_json::{Map, Value};
pub type Configuration = Map<String, Value>;

/// Implementations provide lifecycle operations and configuration records through this contract.
pub trait IntegrationRuntime {
    type Error;
    fn start(&mut self) -> Result<(i64, i64), Self::Error>;
    fn reconnect_mcp(&mut self, server_id: Option<&str>) -> Result<i64, Self::Error>;
    fn disconnect_mcp(&mut self, server_id: &str) -> Result<(), Self::Error>;
    fn mcp_status(&self) -> Result<Vec<Configuration>, Self::Error>;
    fn lsp_status(&self) -> Result<Vec<Configuration>, Self::Error>;
    fn restart_lsp(&mut self, server_id: Option<&str>) -> Result<(), Self::Error>;
    fn stop_lsp(&mut self, server_id: Option<&str>) -> Result<(), Self::Error>;
    fn close(&mut self) -> Result<(), Self::Error>;
}
pub trait ServerConfig {
    type Error;
    fn list_servers(&self) -> Result<Vec<Configuration>, Self::Error>;
    fn remove_server(&mut self, server_id: &str) -> Result<bool, Self::Error>;
    fn set_enabled(&mut self, server_id: &str, enabled: bool) -> Result<bool, Self::Error>;
}
pub trait McpConfig: ServerConfig {
    fn get_server(&self, server_id: &str) -> Result<Option<Configuration>, Self::Error>;
    fn add_server(&mut self, cfg: Configuration) -> Result<(), Self::Error>;
}
pub trait LspConfig: ServerConfig {
    fn get_auto_diagnostics(&self) -> Result<bool, Self::Error>;
    fn set_auto_diagnostics(&mut self, enabled: bool) -> Result<(), Self::Error>;
}

pub struct IntegrationService<R, M, L> {
    runtime: R,
    mcp_config: M,
    lsp_config: L,
}

impl<R: IntegrationRuntime, M: McpConfig, L: LspConfig> IntegrationService<R, M, L> {
    pub fn new(runtime: R, mcp_config: M, lsp_config: L) -> Self {
        Self {
            runtime,
            mcp_config,
            lsp_config,
        }
    }
    pub fn start(&mut self) -> Result<(i64, i64), R::Error> {
        self.runtime.start()
    }
    pub fn reconnect_mcp(&mut self, server_id: Option<&str>) -> Result<i64, R::Error> {
        self.runtime.reconnect_mcp(server_id)
    }
    pub fn disconnect_mcp(&mut self, server_id: &str) -> Result<(), R::Error> {
        self.runtime.disconnect_mcp(server_id)
    }
    pub fn mcp_status(&self) -> Result<Vec<Configuration>, R::Error> {
        self.runtime.mcp_status()
    }
    pub fn lsp_status(&self) -> Result<Vec<Configuration>, R::Error> {
        self.runtime.lsp_status()
    }
    pub fn restart_lsp(&mut self, server_id: Option<&str>) -> Result<(), R::Error> {
        self.runtime.restart_lsp(server_id)
    }
    pub fn stop_lsp(&mut self, server_id: Option<&str>) -> Result<(), R::Error> {
        self.runtime.stop_lsp(server_id)
    }
    pub fn close(&mut self) -> Result<(), R::Error> {
        self.runtime.close()
    }
    pub fn mcp_configs(&self) -> Result<Vec<Configuration>, M::Error> {
        self.mcp_config.list_servers()
    }
    pub fn mcp_config(&self, server_id: &str) -> Result<Option<Configuration>, M::Error> {
        self.mcp_config.get_server(server_id)
    }
    pub fn add_mcp_config(&mut self, cfg: Configuration) -> Result<(), M::Error> {
        self.mcp_config.add_server(cfg)
    }
    pub fn remove_mcp_config(&mut self, server_id: &str) -> Result<bool, M::Error> {
        self.mcp_config.remove_server(server_id)
    }
    pub fn set_mcp_enabled(&mut self, server_id: &str, enabled: bool) -> Result<bool, M::Error> {
        self.mcp_config.set_enabled(server_id, enabled)
    }
    pub fn lsp_configs(&self) -> Result<Vec<Configuration>, L::Error> {
        self.lsp_config.list_servers()
    }
    pub fn remove_lsp_config(&mut self, server_id: &str) -> Result<bool, L::Error> {
        self.lsp_config.remove_server(server_id)
    }
    pub fn set_lsp_enabled(&mut self, server_id: &str, enabled: bool) -> Result<bool, L::Error> {
        self.lsp_config.set_enabled(server_id, enabled)
    }
    pub fn auto_diagnostics(&self) -> Result<bool, L::Error> {
        self.lsp_config.get_auto_diagnostics()
    }
    pub fn set_auto_diagnostics(&mut self, enabled: bool) -> Result<(), L::Error> {
        self.lsp_config.set_auto_diagnostics(enabled)
    }
}
