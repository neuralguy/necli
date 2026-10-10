from dataclasses import replace

from necli.application.tools.model_schemas import get_tool_schemas
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor
from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


def get_model_tools(*, registry: ToolRegistry, mode: str = "agent") -> tuple[ToolDescriptor, ...]:
    """Project available mode-specific input contracts for one registry"""
    schemas = get_tool_schemas(
        catalog=RegistryToolCatalog(registry=registry, settings=SettingsAdapter()),
        mode=AgentMode(value=mode),
    )
    descriptors = []

    for schema in schemas:
        function = schema["function"]
        tool = registry.get(name=function["name"])
        descriptors.append(replace(tool.descriptor, input_schema=function["parameters"]))

    return tuple(descriptors)
