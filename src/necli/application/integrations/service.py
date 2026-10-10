class IntegrationService:
    """Own explicit operations for configured MCP and LSP integrations"""

    def __init__(self, *, runtime, mcp_config, lsp_config):
        """Bind one integration runtime and its configuration actions"""
        self._runtime = runtime
        self._mcp_config = mcp_config
        self._lsp_config = lsp_config

    def start(self) -> tuple[int, int]:
        """Start MCP and LSP integrations and return connected server counts"""
        return self._runtime.start()

    def reconnect_mcp(self, *, server_id: str | None = None) -> int:
        """Reconnect all or one MCP server and update registered tools"""
        return self._runtime.reconnect_mcp(server_id=server_id)

    def disconnect_mcp(self, *, server_id: str) -> None:
        """Disconnect one MCP server and remove its registered tools"""
        self._runtime.disconnect_mcp(server_id=server_id)

    def mcp_status(self) -> list[dict]:
        """Return live MCP server status"""
        return self._runtime.mcp_status()

    def lsp_status(self) -> list[dict]:
        """Return live LSP server status"""
        return self._runtime.lsp_status()

    def restart_lsp(self, *, server_id: str | None = None) -> None:
        """Restart all language servers or one configured server"""
        self._runtime.restart_lsp(server_id=server_id)

    def stop_lsp(self, *, server_id: str | None = None) -> None:
        """Stop all language servers or one configured server without restarting"""
        self._runtime.stop_lsp(server_id=server_id)

    def close(self) -> None:
        """Stop owned integration managers"""
        self._runtime.close()

    def mcp_configs(self) -> list[dict]:
        """Return configured MCP servers"""
        return self._mcp_config.list_servers()

    def mcp_config(self, *, server_id: str) -> dict | None:
        """Return one configured MCP server"""
        return self._mcp_config.get_server(server_id=server_id)

    def add_mcp_config(self, *, cfg: dict) -> None:
        """Persist one MCP server configuration"""
        self._mcp_config.add_server(cfg=cfg)

    def remove_mcp_config(self, *, server_id: str) -> bool:
        """Remove one MCP server configuration"""
        return self._mcp_config.remove_server(server_id=server_id)

    def set_mcp_enabled(self, *, server_id: str, enabled: bool) -> bool:
        """Set whether one MCP server is enabled"""
        return self._mcp_config.set_enabled(server_id=server_id, enabled=enabled)

    def lsp_configs(self) -> list[dict]:
        """Return configured language servers"""
        return self._lsp_config.list_servers()

    def remove_lsp_config(self, *, server_id: str) -> bool:
        """Remove one language-server configuration"""
        return self._lsp_config.remove_server(server_id=server_id)

    def set_lsp_enabled(self, *, server_id: str, enabled: bool) -> bool:
        """Set whether one language server is enabled"""
        return self._lsp_config.set_enabled(server_id=server_id, enabled=enabled)

    def auto_diagnostics(self) -> bool:
        """Return whether automatic diagnostics are enabled"""
        return self._lsp_config.get_auto_diagnostics()

    def set_auto_diagnostics(self, *, enabled: bool) -> None:
        """Set whether automatic diagnostics are enabled"""
        self._lsp_config.set_auto_diagnostics(enabled=enabled)
