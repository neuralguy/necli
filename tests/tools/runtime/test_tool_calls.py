from __future__ import annotations

from necli.application.prompts.context import REPEAT_TOOL_NOTICE
from necli.application.tools.tool_calls import build_repeat_tool_notice, native_tool_calls_to_calls


def test_shell_command_is_taken_from_arguments():
    """Assert shell conversions carry the command text and the provider identifier"""
    calls = native_tool_calls_to_calls(
        [{"name": "shell", "args": {"command": "echo hi"}, "id": "c1"}]
    )

    assert len(calls) == 1
    assert calls[0].tool_name == "shell"
    assert calls[0].command == "echo hi"
    assert calls[0].id == "c1"


def test_non_shell_command_uses_the_tool_name():
    """Assert non-shell conversions use the tool name as the display command"""
    calls = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a.txt"}, "id": "c2"}])

    assert calls[0].tool_name == "read"
    assert calls[0].command == "read"


def test_missing_identifier_becomes_empty():
    """Assert absent and null provider identifiers become the empty string"""
    calls = native_tool_calls_to_calls(
        [{"name": "read", "args": {}}, {"name": "grep", "args": {}, "id": None}]
    )

    assert calls[0].id == ""
    assert calls[1].id == ""


def test_arguments_are_preserved_unchanged():
    """Assert converted calls keep the original argument dictionary"""
    args = {"command": "ls", "background": True}

    calls = native_tool_calls_to_calls([{"name": "shell", "args": args, "id": "c3"}])

    assert calls[0].args == args
    assert calls[0].args is args


def test_empty_input_yields_no_calls():
    """Assert an empty provider batch converts to an empty call list"""

    assert native_tool_calls_to_calls([]) == []


def test_repeated_successful_call_emits_notice():
    """Assert an identical repeated successful call emits the repeat notice"""
    previous = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a"}, "id": "r1"}])
    fresh = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a"}, "id": "r1"}])

    notice = build_repeat_tool_notice(previous_executed=[(previous[0], True)], calls=fresh)

    assert notice == REPEAT_TOOL_NOTICE


def test_failed_previous_call_emits_no_notice():
    """Assert a repeated call whose previous run failed emits no notice"""
    calls = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a"}, "id": "r1"}])

    notice = build_repeat_tool_notice(previous_executed=[(calls[0], False)], calls=calls)

    assert notice == ""


def test_changed_arguments_emit_no_notice():
    """Assert a repeated tool with changed arguments emits no notice"""
    previous = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a"}, "id": "r1"}])
    fresh = native_tool_calls_to_calls([{"name": "read", "args": {"path": "b"}, "id": "r2"}])

    notice = build_repeat_tool_notice(previous_executed=[(previous[0], True)], calls=fresh)

    assert notice == ""


def test_empty_rounds_emit_no_notice():
    """Assert empty rounds and empty history emit no notice"""
    calls = native_tool_calls_to_calls([{"name": "read", "args": {"path": "a"}, "id": "r1"}])

    assert build_repeat_tool_notice(previous_executed=None, calls=calls) == ""
    assert build_repeat_tool_notice(previous_executed=[(calls[0], True)], calls=[]) == ""
