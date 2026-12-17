use crate::{
    application::integrations::service::IntegrationService,
    infrastructure::{
        configuration::{lsp::LspConfig, mcp::McpConfig},
        integrations::runtime::IntegrationRuntime,
        tools::runtime::catalog::ToolRegistry,
    },
};
use parking_lot::Mutex;
use std::sync::Arc;
use tokio::sync::watch;

pub type RuntimeIntegrationService<R = IntegrationRuntime> =
    Mutex<IntegrationService<R, McpConfig, LspConfig>>;

pub fn create_integration_service(registry: Arc<ToolRegistry>) -> Arc<RuntimeIntegrationService> {
    Arc::new(Mutex::new(IntegrationService::new(
        IntegrationRuntime::new(registry),
        McpConfig,
        LspConfig,
    )))
}

/// Terminal initialization runs concurrently with the UI. Its close signal
/// cancels any in-flight MCP handshake, not already initialized sessions.
pub(crate) fn create_terminal_integration_service(
    registry: Arc<ToolRegistry>,
    closed: watch::Receiver<bool>,
) -> Arc<RuntimeIntegrationService> {
    let mut runtime = IntegrationRuntime::new(registry);
    runtime._mcp = runtime._mcp.with_startup_close(closed);
    Arc::new(Mutex::new(IntegrationService::new(
        runtime, McpConfig, LspConfig,
    )))
}
