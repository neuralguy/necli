from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.tools import ToolCall, ToolResult


def test_tool_call_requires_command():
    """Assert constructing a tool call without a command fails"""

    with pytest.raises(TypeError):
        ToolCall()


def test_tool_call_repr_truncates_and_escapes():
    """Assert the compact representation truncates long commands and escapes newlines"""
    call = ToolCall(command="a\nb" + "x" * 100)

    representation = repr(call)

    assert "\\n" in representation
    assert "x" * 100 not in representation


def test_to_dict_keeps_only_provider_fields():
    """Assert the base serialization drops image, elapsed, and fatal fields"""
    result = ToolResult(
        name="shell",
        status="ok",
        output="done",
        exit_code=0,
        command="echo",
        image_path=Path("a.png"),
        elapsed=1.5,
        fatal=True,
    )

    assert result.to_dict() == {
        "name": "shell",
        "status": "ok",
        "output": "done",
        "exit_code": 0,
        "command": "echo",
    }


def test_to_dict_emits_truthy_extension_fields():
    """Assert truthy extension fields are serialized while falsy ones stay omitted"""
    full = ToolResult(
        name="read",
        status="ok",
        output="x",
        exit_code=0,
        command="read",
        full_content=True,
        line_starts=[3, 7],
        patch_changes=[{"patch_index": 0}],
    )
    minimal = ToolResult(
        name="read",
        status="ok",
        output="x",
        exit_code=0,
        command="read",
        full_content=False,
        line_starts=[],
        patch_changes=[],
    )

    full_dict = full.to_dict()
    minimal_dict = minimal.to_dict()

    assert full_dict["full_content"] is True
    assert full_dict["line_starts"] == [3, 7]
    assert full_dict["patch_changes"] == [{"patch_index": 0}]
    assert "full_content" not in minimal_dict
    assert "line_starts" not in minimal_dict
    assert "patch_changes" not in minimal_dict


def test_to_dict_copies_list_and_change_containers():
    """Assert returned list and patch-change containers are decoupled copies"""
    result = ToolResult(
        name="patch_file",
        status="ok",
        output="x",
        exit_code=0,
        command="patch",
        line_starts=[3],
        patch_changes=[{"patch_index": 0}],
    )

    serialized = result.to_dict()
    serialized["line_starts"].append(9)
    serialized["patch_changes"][0]["patch_index"] = 99
    serialized["patch_changes"].append({"patch_index": 1})

    assert result.line_starts == [3]
    assert result.patch_changes[0]["patch_index"] == 0
    assert len(result.patch_changes) == 1


def test_background_notification_is_frozen():
    """Assert background notifications reject attribute mutation"""
    notification = BackgroundTaskNotification(
        task_id="t1",
        source_tool_call_id="c1",
        status="running",
        exit_code=0,
        elapsed_seconds=1.0,
        command="ls",
        cwd="/tmp",
        output="out",
    )

    with pytest.raises(dataclasses.FrozenInstanceError):
        notification.task_id = "t2"
