from __future__ import annotations

from necli.application.tools.tool_calls import native_tool_calls_to_calls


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


def test_empty_input_yields_no_calls():
    """Assert an empty provider batch converts to an empty call list"""

    assert native_tool_calls_to_calls([]) == []
