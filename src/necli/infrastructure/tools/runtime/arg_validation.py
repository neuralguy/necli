from __future__ import annotations

import copy
import json
from functools import lru_cache
from typing import Any

from jsonschema import FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError, best_match
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for

from necli.core.models.tools import ToolDescriptor


def _schema_accepts(schema: dict[str, Any], json_type: str) -> bool:
    """Report whether a property schema or one of its variants declares the given JSON type"""
    if schema.get("type") == json_type:
        return True

    variants = [*schema.get("anyOf", []), *schema.get("oneOf", [])]

    for variant in variants:
        if isinstance(variant, dict) and variant.get("type") == json_type:
            return True

    return False


def _remove_optional_nulls(
    args: dict[str, Any],
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Recursively remove null placeholders, including the stringified form, for optional fields."""
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    normalized: dict[str, Any] = {}

    for key, value in args.items():
        property_schema = properties.get(key)

        if not isinstance(property_schema, dict):
            normalized[key] = value
            continue

        if key not in required:
            if value is None:
                continue

            if value == "null":
                if property_schema.get("type") != "string":
                    continue

                enum = property_schema.get("enum")

                if isinstance(enum, list) and "null" not in enum:
                    continue

        if isinstance(value, dict):
            value = _remove_optional_nulls(args=value, schema=property_schema)

        elif isinstance(value, list):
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


def _parse_stringified_container(value: str, schema: dict[str, Any]) -> Any:
    """Parse one stringified JSON array or object when the schema accepts the parsed type"""
    if not value.startswith(("[", "{")):
        return value

    try:
        parsed = json.loads(value)

    except json.JSONDecodeError:
        return value

    if isinstance(parsed, list) and _schema_accepts(schema=schema, json_type="array"):
        return parsed

    if isinstance(parsed, dict) and _schema_accepts(schema=schema, json_type="object"):
        return parsed

    return value


def _unwrap_stringified_json(
    args: dict[str, Any],
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Recursively parse stringified JSON containers for properties that accept them"""
    properties = schema.get("properties", {})
    normalized: dict[str, Any] = {}

    for key, value in args.items():
        property_schema = properties.get(key)

        if isinstance(value, str) and isinstance(property_schema, dict):
            value = _parse_stringified_container(value=value, schema=property_schema)

        if isinstance(value, dict) and isinstance(property_schema, dict):
            value = _unwrap_stringified_json(args=value, schema=property_schema)
        elif isinstance(value, list) and isinstance(property_schema, dict):
            item_schema = property_schema.get("items")

            if isinstance(item_schema, dict):
                value = [
                    _unwrap_stringified_json(args=item, schema=item_schema)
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
    *,
    validator: Validator | None,
) -> dict[str, Any]:
    """Fill missing arguments without inserting null defaults disallowed by the schema"""
    properties = schema.get("properties", {})

    if not isinstance(properties, dict):
        return dict(args)

    normalized = dict(args)

    for key, property_schema in properties.items():
        if not isinstance(property_schema, dict):
            continue

        if key not in normalized:
            if "default" in property_schema:
                default = property_schema["default"]

                if default is not None or validator is None or validator.evolve(schema=property_schema).is_valid(instance=None):
                    normalized[key] = copy.deepcopy(x=default)

            continue

        value = normalized[key]

        if isinstance(value, dict) and isinstance(property_schema.get("properties"), dict):
            normalized[key] = _apply_defaults(args=value, schema=property_schema, validator=validator)
        elif isinstance(value, list) and isinstance(property_schema.get("items"), dict):
            item_schema = property_schema["items"]

            if isinstance(item_schema.get("properties"), dict):
                filled_items: list[Any] = []

                for item in value:
                    if isinstance(item, dict):
                        filled_items.append(_apply_defaults(args=item, schema=item_schema, validator=validator))
                    else:
                        filled_items.append(item)

                normalized[key] = filled_items

    return normalized


def _nonblank_error(*, args: dict[str, Any], fields: tuple[str, ...]) -> ValidationError | None:
    """Find the first whitespace-only field or array item subject to local validation"""
    for field in fields:
        value = args.get(field)

        if isinstance(value, list):
            for index, item in enumerate(value):
                if not item.strip():
                    return ValidationError(message="must contain a non-whitespace character", path=(field, index))

        elif isinstance(value, str) and not value.strip():
            return ValidationError(message="must contain a non-whitespace character", path=(field,))

    return None


def _error_descriptions(error: ValidationError, schema: dict[str, Any]) -> list[str]:
    """Find root schema descriptions for properties implicated by a validation error"""
    property_schema: Any = schema

    for part in error.absolute_path:
        if not isinstance(property_schema, dict):
            return []

        if isinstance(part, int):
            property_schema = property_schema.get("items")
        else:
            property_schema = property_schema.get("properties", {}).get(part)

    if not isinstance(property_schema, dict):
        return []

    if error.validator == "required" and isinstance(error.instance, dict):
        properties = property_schema.get("properties", {})
        descriptions = []

        for name in error.validator_value:
            missing_schema = properties.get(name)

            if name not in error.instance and isinstance(missing_schema, dict):
                description = missing_schema.get("description")

                if isinstance(description, str) and description:
                    descriptions.append(description)

        return descriptions

    description = property_schema.get("description")

    if isinstance(description, str) and description:
        return [description]

    return []


def _schema_key(*, value: Any) -> tuple:
    """Encode JSON schema content without losing key order or scalar types"""
    kind = type(value)

    if kind is dict:
        return kind, tuple((_schema_key(value=key), _schema_key(value=item)) for key, item in value.items())

    if kind is list:
        return kind, tuple(_schema_key(value=item) for item in value)

    if kind is float:
        return kind, value.hex()

    if kind in (str, int, bool, type(None)):
        return kind, value

    raise TypeError(kind)


def _schema_from_key(*, key: tuple) -> Any:
    """Build a private schema snapshot from its ordered content"""
    kind, value = key

    if kind is dict:
        return {_schema_from_key(key=name): _schema_from_key(key=item) for name, item in value}

    if kind is list:
        return [_schema_from_key(key=item) for item in value]

    if kind is float:
        return float.fromhex(value)

    return value


def _build_validator(*, schema: dict[str, Any]) -> tuple[dict[str, Any], Validator | None, str | None]:
    """Prepare instance validation or retain the exact schema error"""
    validator_class = validator_for(schema=schema)

    try:
        validator_class.check_schema(schema=schema)
    except SchemaError as error:
        return schema, None, error.message

    return schema, validator_class(schema=schema, format_checker=FormatChecker(formats=["date"])), None


@lru_cache(maxsize=128)
def _prepare_validator(*, key: tuple) -> tuple[dict[str, Any], Validator | None, str | None]:
    """Reuse a checked validator and its isolated effective schema by content"""
    return _build_validator(schema=_schema_from_key(key=key))


def validate_json_value(*, value: Any, schema: dict[str, Any], label: str) -> None:
    """Validate data loaded from a file without applying model argument coercion"""
    _, validator, schema_error = _prepare_validator(key=_schema_key(value=schema))

    if validator is None:
        raise ValueError(f"Invalid schema for {label}: {schema_error}")

    error = best_match(errors=validator.iter_errors(instance=value))

    if error is not None:
        raise ValueError(f"Invalid {label} at {error.json_path}: {error.message}")


def validate_and_normalize(
    tool_name: str,
    args: dict[str, Any],
    *,
    descriptor: ToolDescriptor | None,
) -> tuple[dict[str, Any], str | None]:
    """Validate tool arguments and return a handler-safe copy or a precise error."""
    if isinstance(args, dict) and args.get("_invalid_json") is True:
        raw_args = args.get("_raw_args", "")
        parse_error = args.get("_parse_error", "parse error")

        return args, (
            f"Tool arguments for {tool_name} are not valid JSON: {parse_error}. "
            f"Raw arguments: {str(raw_args)[:500]}. "
            f"Re-emit the call with valid JSON escaping backslashes and quotes"
        )

    if descriptor is None:
        return args, f"No argument schema is registered for tool '{tool_name}'"

    schema = dict(descriptor.input_schema)

    try:
        key = _schema_key(value=schema)
    except (TypeError, RecursionError):
        schema, validator, schema_error = _build_validator(schema=copy.deepcopy(x=schema))
    else:
        schema, validator, schema_error = _prepare_validator(key=key)

    normalized = _unwrap_stringified_json(args=args, schema=schema)
    normalized = _remove_optional_nulls(args=normalized, schema=schema)
    normalized = _coerce_scalar_strings(value=normalized, schema=schema)
    normalized = _apply_defaults(args=normalized, schema=schema, validator=validator)

    if validator is None:
        return normalized, f"Invalid argument schema for tool '{tool_name}': {schema_error}"

    error = best_match(errors=validator.iter_errors(instance=normalized))

    if error is None:
        error = _nonblank_error(args=normalized, fields=descriptor.nonblank_arguments)

    if error is not None:
        message = f"Invalid arguments for {tool_name} at {error.json_path}: {error.message}"
        descriptions = _error_descriptions(error=error, schema=schema)

        if descriptions:
            message += f" Description: {'. '.join(descriptions)}"

        return normalized, message

    if descriptor.argument_error is not None:
        return normalized, descriptor.argument_error(args=normalized)

    return normalized, None
