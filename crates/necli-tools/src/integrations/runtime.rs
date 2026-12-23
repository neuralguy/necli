use crate::{
    application::integrations::service::IntegrationRuntime as Runtime,
    core::models::primitives::JsonMap,
    infrastructure::{
        configuration::{lsp as lsp_config, mcp as mcp_config},
        tools::{
            lsp_client::{init_lsp_from_config, LSPManager},
            mcp_client::{register_mcp_tools, MCPManager},
            runtime::catalog::ToolRegistry,
        },
    },
};
use std::sync::Arc;
pub type RuntimeIntegrationService<R = IntegrationRuntime> = parking_lot::Mutex<
    necli_application::integrations::service::IntegrationService<
        R,
        mcp_config::McpConfig,
        lsp_config::LspConfig,
    >,
>;

type StatusProbe = Arc<dyn Fn() -> Result<Vec<JsonMap>, String> + Send + Sync>;
type ShutdownOperation = Arc<dyn Fn() -> Result<(), String> + Send + Sync>;

/// Instance-owned lifecycle boundaries for replaceable status and shutdown
/// operations without replacing the real transport managers.
#[derive(Default)]
pub struct IntegrationLifecycleBindings {
    pub mcp_status: Option<StatusProbe>,
    pub lsp_status: Option<StatusProbe>,
    pub shutdown_mcp: Option<ShutdownOperation>,
    pub shutdown_lsp: Option<ShutdownOperation>,
}

/// Own MCP/LSP manager instances and the tools registered for this runtime.
pub struct IntegrationRuntime {
    pub _registry: Arc<ToolRegistry>,
    pub _mcp: MCPManager,
    pub _lsp: LSPManager,
    pub lifecycle: IntegrationLifecycleBindings,
}
impl IntegrationRuntime {
    pub fn new(registry: Arc<ToolRegistry>) -> Self {
        Self {
            _registry: registry,
            _mcp: MCPManager::new(),
            _lsp: LSPManager::new(),
            lifecycle: Default::default(),
        }
    }
    fn shutdown_mcp(&self) -> Result<(), String> {
        if let Some(close) = &self.lifecycle.shutdown_mcp {
            close()
        } else {
            self._mcp.shutdown();
            Ok(())
        }
    }
    fn shutdown_lsp(&self) -> Result<(), String> {
        if let Some(close) = &self.lifecycle.shutdown_lsp {
            close()
        } else {
            self._lsp.shutdown();
            Ok(())
        }
    }
}
impl Runtime for IntegrationRuntime {
    type Error = String;
    fn start(&mut self) -> Result<(i64, i64), String> {
        self._mcp.connect_all(&mcp_config::list_servers()?);
        register_mcp_tools(&self._mcp, self._registry.as_ref());
        let lsp_count = init_lsp_from_config(&self._lsp, &lsp_config::list_servers());
        Ok((lsp_count, self._mcp.connected()))
    }
    fn reconnect_mcp(&mut self, server_id: Option<&str>) -> Result<i64, String> {
        if let Some(id) = server_id {
            self.disconnect_mcp(id)?;
            if let Some(cfg) = mcp_config::get_server(id)?.filter(|cfg| {
                cfg.get("enabled")
                    .is_none_or(crate::core::model_mapper::truthy)
            }) {
                self._mcp.connect(&cfg)?;
            }
        } else {
            for name in self._registry.names() {
                if name.starts_with("mcp__") {
                    self._registry.unregister(&name);
                }
            }
            self._mcp.shutdown();
            self._mcp = MCPManager::new();
            self._mcp.connect_all(&mcp_config::list_servers()?);
        }
        register_mcp_tools(&self._mcp, self._registry.as_ref());
        Ok(self._mcp.connected())
    }
    fn disconnect_mcp(&mut self, server_id: &str) -> Result<(), String> {
        self._mcp.disconnect(server_id);
        for name in self._registry.names() {
            if name.starts_with(&format!("mcp__{server_id}__")) {
                self._registry.unregister(&name);
            }
        }
        Ok(())
    }
    fn mcp_status(&self) -> Result<Vec<JsonMap>, String> {
        self.lifecycle
            .mcp_status
            .as_ref()
            .map_or_else(|| Ok(self._mcp.list_servers_info()), |probe| probe())
    }
    fn lsp_status(&self) -> Result<Vec<JsonMap>, String> {
        self.lifecycle
            .lsp_status
            .as_ref()
            .map_or_else(|| Ok(self._lsp.list_servers_info()), |probe| probe())
    }
    fn restart_lsp(&mut self, server_id: Option<&str>) -> Result<(), String> {
        let keys = self._lsp.servers.read().keys().cloned().collect::<Vec<_>>();
        for key in keys {
            if server_id.is_none_or(|id| key.starts_with(&format!("{id}@"))) {
                self._lsp.disconnect_by_key(&key);
            }
        }
        init_lsp_from_config(&self._lsp, &lsp_config::list_servers());
        Ok(())
    }
    fn stop_lsp(&mut self, server_id: Option<&str>) -> Result<(), String> {
        if let Some(id) = server_id {
            let keys = self._lsp.servers.read().keys().cloned().collect::<Vec<_>>();
            for key in keys {
                if key.starts_with(&format!("{id}@")) {
                    self._lsp.disconnect_by_key(&key);
                }
            }
        } else {
            self.shutdown_lsp()?;
        }
        Ok(())
    }
    fn close(&mut self) -> Result<(), String> {
        let mcp = self.shutdown_mcp();
        let lsp = self.shutdown_lsp();
        // Both managers stop even when the first reports an error. As in the
        // original finally block, a later LSP error takes precedence.
        lsp.and(mcp)
    }
}
