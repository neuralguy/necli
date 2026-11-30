from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any


def _walk_schema_nodes(node: Any) -> Iterator[dict]:
    """Visit each JSON Schema dictionary after its children"""
    if isinstance(node, dict):
        for value in node.values():
            yield from _walk_schema_nodes(node=value)

        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _walk_schema_nodes(node=item)


def _is_strict_compatible(params: dict) -> bool:
    """Report whether every object declares properties for strict conversion"""
    for node in _walk_schema_nodes(node=params):
        properties = node.get("properties")

        if node.get("type") == "object" and not (isinstance(properties, dict) and properties):
            return False

    return True


def _make_nullable(prop: dict) -> None:
    """Make an optional property accept a provider null placeholder"""
    declared_type = prop.get("type")

    if isinstance(declared_type, str):
        prop["type"] = [declared_type, "null"]
    elif isinstance(declared_type, list) and "null" not in declared_type:
        prop["type"] = [*declared_type, "null"]

    if isinstance(prop.get("enum"), list) and None not in prop["enum"]:
        prop["enum"] = [*prop["enum"], None]

    branches = prop.get("anyOf") or prop.get("oneOf")

    if isinstance(branches, list):
        prop.pop("oneOf", None)
        prop["anyOf"] = [*branches, {"type": "null"}]


def _to_strict_params(params: dict) -> dict:
    """Convert declared input parameters to provider structured-output constraints"""
    schema = copy.deepcopy(x=params)

    for node in _walk_schema_nodes(node=schema):
        if not node:
            node["type"] = "string"

        branches = node.get("anyOf") or node.get("oneOf")
        object_constraint_branches = isinstance(branches, list) and all(
            isinstance(branch, dict)
            and "type" not in branch
            and ("required" in branch or "properties" in branch)
            for branch in branches
        )

        if object_constraint_branches:
            node.pop("anyOf", None)
            node.pop("oneOf", None)
        elif "oneOf" in node:
            node["anyOf"] = node.pop("oneOf")

        node.pop("allOf", None)
        node.pop("uniqueItems", None)
        node.pop("default", None)
        properties = node.get("properties")
        declared_type = node.get("type")
        is_object = declared_type == "object" or (isinstance(declared_type, list) and "object" in declared_type)

        if is_object and isinstance(properties, dict) and properties:
            required = [name for name in node.get("required", []) if name in properties]

            for name, prop in properties.items():
                if name not in required:
                    _make_nullable(prop=prop)

            node["required"] = sorted({*required, *properties})
            node["additionalProperties"] = False

    return schema


def _remove_claude_constraints(schema: dict[str, Any]) -> None:
    """Remove unsupported constraints from schema nodes while preserving data"""
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "maxItems", "uniqueItems"):
        schema.pop(key, None)

    if "minItems" in schema and schema["minItems"] not in (0, 1):
        schema.pop("minItems")

    for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        for child in schema.get(key, {}).values():
            if isinstance(child, dict):
                _remove_claude_constraints(schema=child)

    for key in ("items", "additionalProperties", "contains", "not", "if", "then", "else", "propertyNames", "unevaluatedProperties", "unevaluatedItems"):
        child = schema.get(key)

        if isinstance(child, dict):
            _remove_claude_constraints(schema=child)

    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        for child in schema.get(key, []):
            if isinstance(child, dict):
                _remove_claude_constraints(schema=child)


def _tools_for_model(*, tools: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    """Remove unsupported constraints for Claude model families"""
    parts = model.lower().translate(str.maketrans({char: " " for char in "-_/.:@"})).split()

    if "claude" not in parts or not {"opus", "sonnet", "haiku", "fable", "mythos"}.intersection(parts):
        return [_to_strict_tool(tool=tool) for tool in tools]

    result = copy.deepcopy(x=tools)

    for tool in result:
        tool["function"]["strict"] = False
        schema = tool["function"]["parameters"]

        for key in ("oneOf", "allOf", "anyOf"):
            schema.pop(key, None)

        _remove_claude_constraints(schema=schema)

    return result


def _to_strict_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Convert one compatible schema without mutating its registration"""
    params = tool["function"]["parameters"]

    name = tool["function"].get("name", "")

    if name == "finish" or name.startswith("mcp__"):
        result = copy.deepcopy(x=tool)
        result["function"]["strict"] = False
        return result

    if not _is_strict_compatible(params=params):
        return copy.deepcopy(x=tool)

    result = copy.deepcopy(x=tool)
    result["function"]["parameters"] = _to_strict_params(params=params)
    result["function"]["strict"] = True
    return result
