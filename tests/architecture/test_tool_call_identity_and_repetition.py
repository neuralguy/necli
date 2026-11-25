from __future__ import annotations

from necli.application.tools.tool_calls import native_tool_calls_to_calls, tool_call_identity


def test_call_identity_ignores_provider_ids_and_normalizes_argument_key_order() -> None:
    first = native_tool_calls_to_calls(
        [{"name": "read", "args": {"path": "a", "line": 3}, "id": "provider-1"}]
    )[0]
    second = native_tool_calls_to_calls(
        [{"name": "read", "args": {"line": 3, "path": "a"}, "id": "provider-2"}]
    )[0]

    assert tool_call_identity(first) == tool_call_identity(second)

    different = native_tool_calls_to_calls(
        [{"name": "read", "args": {"path": "a", "line": 4}, "id": "provider-1"}]
    )[0]
    assert tool_call_identity(first) != tool_call_identity(different)
