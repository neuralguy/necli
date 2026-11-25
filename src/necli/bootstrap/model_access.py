from necli.application.model_access import ApplicationModelAccess
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.application.tools.model_schemas import get_tool_schemas


def get_model_access() -> ApplicationModelAccess:
    """Construct injected auxiliary model access"""
    return ApplicationModelAccess(schema_provider=get_tool_schemas, gateway=ProviderModelGateway())
