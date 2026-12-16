from collections.abc import Sequence
from copy import deepcopy
from typing import Any

from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.tools import ToolCatalog


def _compact_schema(*, schema: dict[str, Any]) -> dict[str, Any]:
    """Keep argument shapes and hints while omitting local validation constraints"""
    compact = {key: deepcopy(x=schema[key]) for key in (
        "type", "description", "enum", "const", "default", "required", "additionalProperties",
    ) if key in schema}

    if "properties" in schema:
        compact["properties"] = {
            name: _compact_schema(schema=property_schema)
            for name, property_schema in schema["properties"].items()
        }

    if "items" in schema:
        compact["items"] = _compact_schema(schema=schema["items"])

    for keyword in ("anyOf", "oneOf"):
        if keyword in schema and all("type" in branch for branch in schema[keyword]):
            compact[keyword] = [_compact_schema(schema=branch) for branch in schema[keyword]]

    return compact


def model_tool_schema(*, descriptor: ToolDescriptor) -> dict[str, Any]:
    """Copy the model-facing schema independently of local validation"""
    schema = descriptor.model_input_schema

    if schema is None:
        schema = descriptor.input_schema

    if descriptor.compact_model_schema:
        parameters = _compact_schema(schema=dict(schema))
    else:
        parameters = deepcopy(x=dict(schema))

    return {
        "type": "function",
        "function": {
            "name": descriptor.name,
            "description": descriptor.description,
            "parameters": parameters,
        },
    }


def model_tool_schemas(*, descriptors: Sequence[ToolDescriptor]) -> list[dict[str, Any]]:
    """Build model-facing schemas for the selected descriptors"""
    return [model_tool_schema(descriptor=descriptor) for descriptor in descriptors]


def get_tool_schemas(*, catalog: ToolCatalog, mode: AgentMode) -> list[dict[str, Any]]:
    """Project enabled mode-specific schemas selected by the catalog"""
    return model_tool_schemas(descriptors=catalog.descriptors(mode=mode))
