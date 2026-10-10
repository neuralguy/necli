from necli.application.integrations.service import IntegrationService
from necli.infrastructure.configuration import lsp, mcp
from necli.infrastructure.integrations.runtime import IntegrationRuntime


def create_integration_service(*, registry):
    """Create integration operations bound to one runtime tool registry"""
    runtime = IntegrationRuntime(registry=registry)
    return IntegrationService(runtime=runtime, mcp_config=mcp, lsp_config=lsp)
