from functools import partial

from necli.infrastructure.configuration import lsp as lsp_config
from necli.infrastructure.configuration import mcp as mcp_config
from necli.infrastructure.tools.lsp_client import TOOL as LSP_REFERENCES_TOOL
from necli.infrastructure.tools.lsp_client import (
    LSPManager,
    execute_lsp_references,
    init_lsp_from_config,
)
from necli.infrastructure.tools.mcp_client import MCPManager, register_mcp_tools
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


class IntegrationRuntime:
    """Own integration managers and their registrations for one registry"""

    def __init__(self, *, registry: ToolRegistry) -> None:
        """Bind manager instances, configuration readers, and the runtime registry"""
        self._registry = registry
        self._mcp = MCPManager()
        self._lsp = LSPManager()

    def start(self) -> tuple[int, int]:
        """Start configured MCP and LSP servers and count connected servers"""
        self._mcp.connect_all(configs=mcp_config.list_servers())
        register_mcp_tools(manager=self._mcp, registry=self._registry)
        lsp_count = init_lsp_from_config(manager=self._lsp, configs=lsp_config.list_servers())
        self.register_lsp_tools()
        return (
            lsp_count,
            sum(server.status == "connected" for server in self._mcp.servers.values()),
        )

    def register_lsp_tools(self) -> None:
        """Register the LSP reference tool against the owned manager"""
        self._registry.register(
            tool=RegisteredTool(
                descriptor=LSP_REFERENCES_TOOL.descriptor,
                handler=partial(execute_lsp_references, manager=self._lsp),
                permission_assessor=LSP_REFERENCES_TOOL.permission_assessor,
            )
        )

    def reconnect_mcp(self, *, server_id: str | None = None) -> int:
        """Reconnect enabled MCP servers and refresh their registered tools"""
        if server_id is None:
            for name in self._registry.names():
                if name.startswith("mcp__"):
                    self._registry.unregister(name=name)

            self._mcp.shutdown()
            self._mcp = MCPManager()
            self._mcp.connect_all(configs=mcp_config.list_servers())
        else:
            self.disconnect_mcp(server_id=server_id)
            cfg = mcp_config.get_server(server_id=server_id)

            if cfg is not None and cfg.get("enabled", True):
                self._mcp.connect(cfg=cfg)

        register_mcp_tools(manager=self._mcp, registry=self._registry)
        return sum(server.status == "connected" for server in self._mcp.servers.values())

    def disconnect_mcp(self, *, server_id: str) -> None:
        """Disconnect one MCP server and remove its registered tools"""
        self._mcp.disconnect(server_id=server_id)

        for name in self._registry.names():
            if name.startswith(f"mcp__{server_id}__"):
                self._registry.unregister(name=name)

    def mcp_status(self) -> list[dict]:
        """Return status for owned MCP servers"""
        return self._mcp.list_servers_info()

    def lsp_status(self) -> list[dict]:
        """Return status for owned language servers"""
        return self._lsp.list_servers_info()

    def restart_lsp(self, *, server_id: str | None = None) -> None:
        """Restart all language servers or one configured server"""
        for key in list(self._lsp.servers):
            if server_id is None or key.startswith(f"{server_id}@"):
                self._lsp.disconnect_by_key(key=key)

        init_lsp_from_config(manager=self._lsp, configs=lsp_config.list_servers())

    def stop_lsp(self, *, server_id: str | None = None) -> None:
        """Stop all language servers or one configured server without restarting"""
        if server_id is None:
            self._lsp.shutdown()
            return

        for key in list(self._lsp.servers):
            if key.startswith(f"{server_id}@"):
                self._lsp.disconnect_by_key(key=key)

    def close(self) -> None:
        """Stop each owned manager once"""
        try:
            self._mcp.shutdown()
        finally:
            self._lsp.shutdown()
