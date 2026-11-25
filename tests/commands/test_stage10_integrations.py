import pytest

from necli.application.integrations.service import IntegrationService
from necli.infrastructure.configuration import lsp, mcp
from necli.infrastructure.integrations.runtime import IntegrationRuntime


class MCPStub:
    def __init__(self):
        self.servers = {"mcp": type("Server", (), {"status": "connected"})()}
        self.closed = 0

    def connect_all(self, *, configs):
        self.configs = configs

    def list_servers_info(self):
        return [{"id": "mcp", "status": "connected"}]

    def shutdown(self):
        self.closed += 1


class LSPStub:
    def __init__(self):
        self.servers = {"lsp@root": type("Server", (), {"status": "connected"})()}
        self.closed = 0
        self.disconnected = []

    def list_servers_info(self):
        return [{"id": "lsp@root", "status": "connected"}]

    def shutdown(self):
        self.closed += 1

    def disconnect_by_key(self, *, key):
        self.disconnected.append(key)
        self.servers.pop(key)


def test_runtime_separates_status_and_closes_managers_once():
    """Check statuses come from their manager and shutdown occurs once per manager"""
    runtime = IntegrationRuntime(registry=object())
    mcp_manager = MCPStub()
    lsp_manager = LSPStub()
    runtime._mcp = mcp_manager
    runtime._lsp = lsp_manager
    assert runtime.mcp_status() == [{"id": "mcp", "status": "connected"}]
    assert runtime.lsp_status() == [{"id": "lsp@root", "status": "connected"}]
    runtime.close()
    assert mcp_manager.closed == 1
    assert lsp_manager.closed == 1


def test_runtime_closes_lsp_when_mcp_shutdown_fails():
    """Check LSP shutdown still occurs when MCP shutdown raises"""
    runtime = IntegrationRuntime(registry=object())
    lsp_manager = LSPStub()

    class FailingMCP(MCPStub):
        def shutdown(self):
            raise RuntimeError("shutdown failed")

    runtime._mcp = FailingMCP()
    runtime._lsp = lsp_manager
    with pytest.raises(RuntimeError, match="shutdown failed"):
        runtime.close()
    assert lsp_manager.closed == 1


def test_runtime_stops_lsp_without_reinitializing(monkeypatch):
    """Check stop-all shuts down the LSP manager without loading configuration"""
    runtime = IntegrationRuntime(registry=object())
    lsp_manager = LSPStub()
    runtime._lsp = lsp_manager
    monkeypatch.setattr(
        "necli.infrastructure.integrations.runtime.init_lsp_from_config",
        lambda **kwargs: pytest.fail("unexpected restart"),
    )
    runtime.stop_lsp()
    assert lsp_manager.closed == 1


def test_integration_service_uses_real_configuration_apis(tmp_path, monkeypatch):
    """Check integration service operations use the configuration module APIs"""
    monkeypatch.setattr(mcp, "MCP_FILE", tmp_path / "mcp.json")
    monkeypatch.setattr(mcp, "_load_failed", False)
    monkeypatch.setattr(lsp, "LSP_FILE", tmp_path / "lsp.json")
    monkeypatch.setattr(lsp, "_load_failed", False)
    service = IntegrationService(runtime=object(), mcp_config=mcp, lsp_config=lsp)

    cfg = {"id": "sample", "command": "server", "args": [], "transport": "stdio", "enabled": True}
    service.add_mcp_config(cfg=cfg)
    assert service.mcp_configs() == [cfg]
    assert service.mcp_config(server_id="sample") == cfg
    assert service.set_mcp_enabled(server_id="sample", enabled=False)
    assert service.mcp_config(server_id="sample")["enabled"] is False
    assert service.remove_mcp_config(server_id="sample")

    monkeypatch.setattr(lsp, "DEFAULT_SERVERS", [cfg])
    lsp.set_auto_diagnostics(enabled=True)
    assert service.auto_diagnostics()
    assert service.lsp_configs() == [cfg]
    assert service.set_lsp_enabled(server_id="sample", enabled=False)
    assert service.lsp_configs()[0]["enabled"] is False
    assert service.remove_lsp_config(server_id="sample")
