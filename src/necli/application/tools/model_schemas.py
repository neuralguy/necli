from collections.abc import Sequence
from copy import deepcopy
from typing import Any

from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.tools import ToolCatalog


def model_tool_schemas(*, descriptors: Sequence[ToolDescriptor]) -> list[dict[str, Any]]:
    """Copy descriptor schemas without changing their validation contract"""
    return [
        {
            "type": "function",
            "function": {
                "name": descriptor.name,
                "description": descriptor.description,
                "parameters": deepcopy(x=dict(descriptor.input_schema)),
            },
        }
        for descriptor in descriptors
    ]


def get_tool_schemas(*, catalog: ToolCatalog, mode: AgentMode) -> list[dict[str, Any]]:
    """Project enabled mode-specific schemas selected by the catalog"""
    return model_tool_schemas(descriptors=catalog.descriptors(mode=mode))
