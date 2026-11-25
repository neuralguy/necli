from dataclasses import replace

import pytest

from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor, ToolPolicy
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
def test_normalization(descriptor, arguments, expected):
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
def test_constraint_errors(descriptor, arguments, message):
    """Check shape, required fields, types, bounds, enums and lengths through JSON Schema"""
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert normalized is not None
    assert error is not None
    assert "Invalid arguments for sample at $" in error
    assert message in error


def test_malformed_json(descriptor):
    """Check malformed JSON diagnostics preserve raw arguments and parse details"""
    arguments = {"_invalid_json": True, "_raw_args": "{bad", "_parse_error": "boom"}
    normalized, error = validate_and_normalize(
        tool_name="sample", args=arguments, descriptor=descriptor
    )
    assert normalized is arguments
    assert "not valid JSON: boom" in error
    assert "{bad" in error


def test_missing_schema():
    """Check missing schemas fail without consulting any registry"""
    normalized, error = validate_and_normalize(tool_name="missing", args={}, descriptor=None)
    assert normalized == {}
    assert error == "No argument schema is registered for tool 'missing'"


def test_invalid_schema(descriptor):
    """Check invalid schemas yield a specific validation error"""
    descriptor = replace(descriptor, input_schema={"type": "unknown"})
    normalized, error = validate_and_normalize(tool_name="sample", args={}, descriptor=descriptor)
    assert normalized == {}
    assert "Invalid argument schema" in error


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
    assert (
        descriptor.input_schema["properties"]["items"]["items"]["properties"]["count"]["default"]
        == 3
    )
