import copy
from dataclasses import replace

import pytest

from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.runtime import arg_validation
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize


@pytest.fixture
def descriptor():
    """Supply a neutral descriptor exercising the supported normalization pipeline"""
    return ToolDescriptor(
        name="sample",
        description="Sample",
        category="test",
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}), scheduling="serial", stream_phase="inline"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 1},
                "enabled": {"type": "boolean", "default": False},
                "mode": {"type": "string", "enum": ["read", "write"]},
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {"count": {"type": "integer", "default": 3}},
                        "additionalProperties": False,
                    },
                },
                "options": {
                    "type": "object",
                    "properties": {"enabled": {"type": "boolean", "default": True}},
                    "additionalProperties": False,
                },
            },
            "required": ["path"],
            "additionalProperties": False,
            "if": {"properties": {"mode": {"const": "write"}}, "required": ["mode"]},
            "then": {"required": ["items"]},
        },
    )


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ({"path": "file"}, {"path": "file", "count": 1, "enabled": False}),
        (
            {"path": "file", "count": "2", "enabled": "TRUE"},
            {"path": "file", "count": 2, "enabled": True},
        ),
        (
            {"path": "file", "count": None, "enabled": "null"},
            {"path": "file", "count": 1, "enabled": False},
        ),
        (
            {"path": "file", "items": '[{"count":"4"}]', "options": '{"enabled":"false"}'},
            {
                "path": "file",
                "items": [{"count": 4}],
                "options": {"enabled": False},
                "count": 1,
                "enabled": False,
            },
        ),
    ],
)
def test_normalizes_arguments_without_mutating_input(descriptor, arguments, expected):
    """Check schema-compatible normalization preserves the original arguments"""
    original = dict(arguments)
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert error is None
    assert normalized == expected
    assert arguments == original


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({}, "'path' is a required property"),
        ({"path": ""}, "non-empty"),
        ({"path": "file", "count": 0}, "minimum"),
        ({"path": "file", "count": 11}, "maximum"),
        ({"path": "file", "count": "invalid"}, "integer"),
        ({"path": "file", "mode": "bogus"}, "not one of"),
        ({"path": "file", "extra": 1}, "Additional properties"),
        ({"path": "file", "mode": "write"}, "'items' is a required property"),
        ({"path": "file", "items": []}, "non-empty"),
    ],
)
def test_rejects_arguments_violating_schema_constraints(descriptor, arguments, message):
    """Check shape, required fields, types, bounds, enums and lengths through JSON Schema"""
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert normalized is not None
    assert error is not None
    assert "Invalid arguments for sample at $" in error
    assert message in error


def test_malformed_json_preserves_raw_arguments_and_parse_error(descriptor):
    """Check malformed JSON diagnostics preserve raw arguments and parse details"""
    arguments = {"_invalid_json": True, "_raw_args": "{bad", "_parse_error": "boom"}
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert normalized is arguments
    assert "not valid JSON: boom" in error
    assert "{bad" in error


def test_missing_schema_returns_error():
    """Check missing schemas fail without consulting any registry"""
    normalized, error = validate_and_normalize(tool_name="missing", args={}, descriptor=None)
    assert normalized == {}
    assert error == "No argument schema is registered for tool 'missing'"


def test_invalid_schema_returns_error(descriptor):
    """Check invalid schemas yield a specific validation error"""
    descriptor = replace(descriptor, input_schema={"type": "unknown", "properties": {"count": {"default": 3}}})

    for tool_name in ("sample", "another"):
        assert validate_and_normalize(tool_name=tool_name, args={}, descriptor=descriptor) == (
            {"count": 3}, f"Invalid argument schema for tool '{tool_name}': 'unknown' is not valid under any of the given schemas",
        )


@pytest.mark.parametrize(
    "arguments, expected, expected_error",
    [
        ({"choice": "null", "text": "null", "literal": "null"},
         {"text": "null", "literal": "null"}, None),
        ({"choice": None}, {}, None),
        ({"required_choice": "null"}, {"required_choice": "null"}, "not one of"),
    ],
)
def test_string_enum_null_placeholders(descriptor, arguments, expected, expected_error):
    """Remove only optional enum placeholders while retaining text and literal values"""
    schema = {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "enum": ["yes", "no"]},
            "text": {"type": "string"},
            "literal": {"type": "string", "enum": ["null", "yes"]},
            "required_choice": {"type": "string", "enum": ["yes"]},
        },
    }

    if "required_choice" in arguments:
        schema["required"] = ["required_choice"]

    descriptor = replace(descriptor, input_schema=schema)
    original = copy.deepcopy(x=arguments)
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert normalized == expected
    assert arguments == original

    if expected_error is None:
        assert error is None
    else:
        assert expected_error in error


@pytest.mark.parametrize(
    "arguments, expected_error",
    [
        ({"mode": "write"},
         "Invalid arguments for sample at $: 'brief' is a required property Description: Brief details"),
        ({"items": [{}]},
         "Invalid arguments for sample at $.items[0]: 'name' is a required property Description: Item name"),
        ({"mode": "safe", "isolate": False},
         "Invalid arguments for sample at $.isolate: True was expected Description: Isolation setting"),
    ],
)
def test_error_descriptions_follow_root_schema(descriptor, arguments, expected_error):
    """Append root property descriptions for conditional and nested validation errors"""
    schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string"},
            "brief": {"type": "string", "description": "Brief details"},
            "isolate": {"type": "boolean", "description": "Isolation setting"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string", "description": "Item name"}},
                    "required": ["name"],
                },
            },
        },
        "allOf": [
            {"if": {"properties": {"mode": {"const": "write"}}, "required": ["mode"]},
             "then": {"required": ["brief"]}},
            {"if": {"properties": {"mode": {"const": "safe"}}, "required": ["mode"]},
             "then": {"properties": {"isolate": {"const": True}}}},
        ],
    }
    descriptor = replace(descriptor, input_schema=schema)
    original = copy.deepcopy(x=arguments)
    _, error = validate_and_normalize(tool_name="sample", args=arguments, descriptor=descriptor)
    assert error == expected_error
    assert arguments == original


@pytest.mark.parametrize("date, expected_error", [
    ("2024-02-29", None),
    ("2023-02-29", "Invalid arguments for sample at $.date: '2023-02-29' is not a 'date'"),
])
def test_repeated_calls_preserve_date_validation_and_isolate_mutable_defaults(descriptor, date, expected_error):
    """Normalize each call anew without letting returned defaults mutate the cached schema"""
    defaults = {"tags": ["initial"]}
    schema = {"properties": {"date": {"format": "date"}, "options": {"default": defaults}}}
    descriptor = replace(descriptor, input_schema=schema)
    args = {"date": date, "options": None}
    first, error = validate_and_normalize(tool_name="sample", args=args, descriptor=descriptor)
    assert error == expected_error
    assert first == {"date": date, "options": {"tags": ["initial"]}}
    first["options"]["tags"].append("from first call")
    assert defaults == {"tags": ["initial"]}
    defaults["tags"].append("from schema")
    assert validate_and_normalize(tool_name="sample", args=args, descriptor=descriptor) == (
        {"date": date, "options": {"tags": ["initial", "from schema"]}}, expected_error,
    )
    schema["properties"]["options"]["default"] = {"tags": ["initial"]}
    assert validate_and_normalize(tool_name="sample", args=args, descriptor=descriptor) == (
        {"date": date, "options": {"tags": ["initial"]}}, expected_error,
    )


def test_equivalent_effective_schemas_share_one_validator(descriptor, monkeypatch):
    """Prepare once for distinct descriptors and again after a schema content change"""
    prepared = []
    validator_for = arg_validation.validator_for

    def track(*, schema):
        """Record preparatory work without replacing the validator"""
        prepared.append(schema)
        return validator_for(schema=schema)

    monkeypatch.setattr(arg_validation, "validator_for", track)
    schema = {"properties": {"cache_probe": {"type": "integer", "default": 93}}}
    first = replace(descriptor, input_schema=schema)
    second = replace(descriptor, name="another", input_schema=copy.deepcopy(x=schema))
    assert validate_and_normalize(tool_name=first.name, args={}, descriptor=first) == ({"cache_probe": 93}, None)
    assert validate_and_normalize(tool_name=second.name, args={}, descriptor=second) == ({"cache_probe": 93}, None)
    assert len(prepared) == 1
    assert prepared[0] is not schema
    schema["properties"]["cache_probe"]["default"] = 94
    assert prepared[0]["properties"]["cache_probe"]["default"] == 93
    assert validate_and_normalize(tool_name=first.name, args={}, descriptor=first) == ({"cache_probe": 94}, None)
    assert len(prepared) == 2


def test_schema_keyword_order_preserves_first_tied_error(descriptor):
    """Keep the original order of conflicting keywords at the same error path"""
    for limits, expected_error in (
        ({"minimum": 5, "maximum": -1}, "0 is less than the minimum of 5"),
        ({"maximum": -1, "minimum": 5}, "0 is greater than the maximum of -1"),
    ):
        schema = {"properties": {"count": limits}}
        assert validate_and_normalize(tool_name="sample", args={"count": 0}, descriptor=replace(descriptor, input_schema=schema)) == (
            {"count": 0}, f"Invalid arguments for sample at $.count: {expected_error}",
        )


def test_nested_defaults_are_isolated(descriptor):
    """Check nested defaults do not mutate argument or schema containers"""
    arguments = {"path": "file", "items": [{}], "options": {}}
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert error is None
    assert normalized["items"] == [{"count": 3}]
    assert normalized["options"] == {"enabled": True}
    assert arguments["items"] == [{}]
    assert arguments["options"] == {}
