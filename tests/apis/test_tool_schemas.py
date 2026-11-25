from copy import deepcopy

from necli.application.tools.model_schemas import model_tool_schemas
from necli.infrastructure.providers.tool_schemas import _to_strict_tool
from necli.infrastructure.tools.finish import TOOL as FINISH


def test_finish_text_remains_optional_for_provider():
    """Keep empty completion arguments valid in the schema sent to the provider"""
    tool = model_tool_schemas(descriptors=[FINISH.descriptor])[0]
    original = deepcopy(x=tool)
    converted = _to_strict_tool(tool=tool)
    assert converted["function"]["strict"] is False
    assert converted["function"]["parameters"] == {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Optional final answer or waiting message shown to the user. Omit to keep the answer already shown without repeating it",
            }
        },
        "required": [],
        "additionalProperties": False,
    }
    assert tool == original


def test_optional_properties_become_nullable():
    """Check provider-only null placeholders and complete required properties"""
    tool = {
        "function": {
            "name": "sample",
            "parameters": {
                "type": "object",
                "properties": {
                    "required": {"type": "string"},
                    "optional": {"type": "string", "enum": ["value"]},
                },
                "required": ["required"],
            },
        }
    }
    original = deepcopy(x=tool)
    converted = _to_strict_tool(tool=tool)
    parameters = converted["function"]["parameters"]
    assert converted["function"]["strict"] is True
    assert parameters["required"] == ["optional", "required"]
    assert parameters["properties"]["optional"]["type"] == ["string", "null"]
    assert parameters["properties"]["optional"]["enum"] == ["value", None]
    assert parameters["additionalProperties"] is False
    assert tool == original


def test_incompatible_objects_remain_non_strict():
    """Check unsupported free-form objects retain their canonical constraints"""
    tool = {
        "function": {"parameters": {"type": "object", "additionalProperties": {"type": "string"}}}
    }
    converted = _to_strict_tool(tool=tool)
    assert converted == tool
    assert converted is not tool
    assert "strict" not in converted["function"]


def test_nested_optional_properties_are_required_without_defaults():
    """Check nested provider conversion leaves canonical constraints intact"""
    tool = {
        "function": {
            "parameters": {
                "type": "object",
                "properties": {
                    "nested": {
                        "type": "object",
                        "properties": {"count": {"type": "integer", "default": 1}},
                        "required": [],
                    }
                },
                "required": ["nested"],
            }
        }
    }
    original = deepcopy(x=tool)
    converted = _to_strict_tool(tool=tool)
    nested = converted["function"]["parameters"]["properties"]["nested"]
    assert nested["required"] == ["count"]
    assert "default" not in nested["properties"]["count"]
    assert tool == original
