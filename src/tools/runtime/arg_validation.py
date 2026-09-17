"""Validate tool arguments against the same JSON Schemas exposed to model providers.

Functions:
    _schema_for_tool - Finds the declared argument schema for a built-in or dynamic MCP tool.
    _remove_optional_nulls - Recursively removes provider-generated null placeholders for optional arguments.
    _coerce_scalar_strings - Converts boolean and integer strings to their declared scalar types.
    _apply_defaults - Fills missing arguments from default values declared in the schema.
    validate_and_normalize - Validates one tool call before its handler receives the arguments
"""

from __future__ import annotations

import copy
from typing import Any

from jsonschema.exceptions import SchemaError, best_match
from jsonschema.validators import validator_for


def _schema_for_tool(tool_name: str) -> dict[str, Any] | None:
    """Return the argument schema declared for a built-in or dynamic MCP tool."""
    from apis.tool_schemas import TOOL_SCHEMAS

    for tool_schema in TOOL_SCHEMAS:
        if tool_schema["function"]["name"] == tool_name:
            return tool_schema["function"]["parameters"]

    if tool_name.startswith("mcp__"):
        from apis.mcp_client import get_mcp_tool_schemas

        for tool_schema in get_mcp_tool_schemas():
            if tool_schema["function"]["name"] == tool_name:
                return tool_schema["function"]["parameters"]

    return None


def _remove_optional_nulls(
    args: dict[str, Any],
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Recursively remove null placeholders added for optional schema fields."""
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    normalized: dict[str, Any] = {}

    for key, value in args.items():
        property_schema = properties.get(key)
        if value is None and key not in required and property_schema is not None:
            continue

        if isinstance(value, dict) and isinstance(property_schema, dict):
            value = _remove_optional_nulls(args=value, schema=property_schema)
        elif isinstance(value, list) and isinstance(property_schema, dict):
            item_schema = property_schema.get("items")
            if isinstance(item_schema, dict):
                value = [
                    _remove_optional_nulls(args=item, schema=item_schema)
                    if isinstance(item, dict)
                    else item
                    for item in value
                ]

        normalized[key] = value

    return normalized


def _coerce_scalar_strings(value: Any, schema: dict[str, Any]) -> Any:
    """Convert boolean and integer strings to their declared scalar types"""
    if isinstance(value, str):
        if schema.get("type") == "integer":
            try:
                return int(value)
            except ValueError:
                return value

        if schema.get("type") == "boolean":
            normalized = value.lower()

            if normalized == "true":
                return True

            if normalized == "false":
                return False

    properties = schema.get("properties")

    if isinstance(value, dict) and isinstance(properties, dict):
        return {
            key: _coerce_scalar_strings(
                value=item,
                schema=properties.get(key, {}),
            )
            for key, item in value.items()
        }

    item_schema = schema.get("items")

    if isinstance(value, list) and isinstance(item_schema, dict):
        return [
            _coerce_scalar_strings(value=item, schema=item_schema) for item in value
        ]

    return value


def _apply_defaults(
    args: dict[str, Any],
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Fill missing arguments from default values declared in the schema"""
    properties = schema.get("properties", {})

    if not isinstance(properties, dict):
        return dict(args)

    normalized = dict(args)

    for key, property_schema in properties.items():
        if not isinstance(property_schema, dict):
            continue

        if key not in normalized:
            if "default" in property_schema:
                normalized[key] = copy.deepcopy(property_schema["default"])

            continue

        value = normalized[key]

        if isinstance(value, dict) and isinstance(property_schema.get("properties"), dict):
            normalized[key] = _apply_defaults(args=value, schema=property_schema)
        elif isinstance(value, list) and isinstance(property_schema.get("items"), dict):
            item_schema = property_schema["items"]

            if isinstance(item_schema.get("properties"), dict):
                filled_items: list[Any] = []

                for item in value:
                    if isinstance(item, dict):
                        filled_items.append(_apply_defaults(args=item, schema=item_schema))
                    else:
                        filled_items.append(item)

                normalized[key] = filled_items

    return normalized


def validate_and_normalize(
    tool_name: str,
    args: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    """Validate tool arguments and return a handler-safe copy or a precise error."""
    schema = _schema_for_tool(tool_name=tool_name)
    if schema is None:
        return args, f"No argument schema is registered for tool '{tool_name}'."

    normalized = _remove_optional_nulls(args=args, schema=schema)
    normalized = _coerce_scalar_strings(value=normalized, schema=schema)
    normalized = _apply_defaults(args=normalized, schema=schema)
    validator_class = validator_for(schema=schema)
    try:
        validator_class.check_schema(schema=schema)
    except SchemaError as error:
        return normalized, f"Invalid argument schema for tool '{tool_name}': {error.message}"

    error = best_match(errors=validator_class(schema).iter_errors(instance=normalized))
    if error is not None:
        return normalized, (
            f"Invalid arguments for {tool_name} at {error.json_path}: {error.message}"
        )

    return normalized, None
