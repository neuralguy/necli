from __future__ import annotations

from necli.application.prompts.context import REPEAT_TOOL_NOTICE
from necli.application.tools.tool_calls import build_repeat_tool_notice, native_tool_calls_to_calls, tool_call_identity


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


def test_repeated_call_warns_only_when_the_previous_execution_succeeded() -> None:
    previous = native_tool_calls_to_calls(
        [{"name": "shell", "args": {"command": "echo ok"}, "id": "previous"}]
    )[0]
    repeated = native_tool_calls_to_calls(
        [{"name": "shell", "args": {"command": "echo ok"}, "id": "current"}]
    )[0]

    assert build_repeat_tool_notice([(previous, True)], [repeated]) == REPEAT_TOOL_NOTICE
    assert build_repeat_tool_notice([(previous, False)], [repeated]) == ""
    assert build_repeat_tool_notice([(previous, True)], []) == ""
    assert build_repeat_tool_notice([], [repeated]) == ""

    different = native_tool_calls_to_calls(
        [{"name": "shell", "args": {"command": "echo other"}, "id": "current"}]
    )[0]
    assert build_repeat_tool_notice([(previous, True)], [different]) == ""
