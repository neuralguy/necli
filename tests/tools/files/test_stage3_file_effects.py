from pathlib import Path

from necli.application.workspace_context import use_working_dir
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.create_file import TOOL as CREATE_TOOL
from necli.infrastructure.tools.files.create_file import create_file
from necli.infrastructure.tools.files.grep import TOOL as GREP_TOOL
from necli.infrastructure.tools.files.grep import execute_grep
from necli.infrastructure.tools.files.patch import TOOL as PATCH_TOOL
from necli.infrastructure.tools.files.patch import patch_file
from necli.infrastructure.tools.files.read import TOOL as READ_TOOL
from necli.infrastructure.tools.files.read import read


def _call(name: str, args: dict) -> ToolCall:
    """Create a filesystem tool call for a test operation"""
    return ToolCall(command=name, tool_name=name, args=args)


def test_create_and_overwrite_record_actual_effects(tmp_path: Path, monkeypatch) -> None:
    """Check filesystem state and effects for creation and overwrite"""
    monkeypatch.chdir(tmp_path)
    with use_working_dir(path=str(tmp_path)):
        created = create_file(call=_call("create_file", {"path": "a.txt", "content": "one\ntwo"}))
        overwritten = create_file(call=_call("create_file", {"path": "a.txt", "content": "new"}))
    assert Path("a.txt").read_text(encoding="utf-8") == "new"
    assert created.effects[0].kind == "create"
    assert overwritten.effects[0].kind == "modify"
    assert all(
        effect.metadata["resource_type"] == "filesystem"
        for effect in (*created.effects, *overwritten.effects)
    )


def test_read_records_raw_resource_and_actual_range(tmp_path: Path, monkeypatch) -> None:
    """Check that a ranged read identifies its requested path and inclusive lines"""
    monkeypatch.chdir(tmp_path)
    Path("a.txt").write_text("one\ntwo\nthree", encoding="utf-8")
    with use_working_dir(path=str(tmp_path)):
        result = read(call=_call("read", {"path": "a.txt", "offset": 2, "limit": 1}))
    assert result.data["path"] == "a.txt"
    assert result.effects[0].resource == "a.txt"
    assert (result.effects[0].start, result.effects[0].end) == (2, 2)
    assert "a.txt lines 2-2 of 3" in result.output


def test_grep_reads_file_resources(tmp_path: Path, monkeypatch) -> None:
    """Check searching an individual file and reporting its filesystem read"""
    monkeypatch.chdir(tmp_path)
    Path("a.txt").write_text("needle\n", encoding="utf-8")
    with use_working_dir(path=str(tmp_path)):
        result = execute_grep(
            call=_call(
                "grep",
                {"path": "a.txt", "pattern": "needle", "case_sensitive": False, "max_results": 100},
            )
        )
    assert result.data["matches"] == 1
    assert result.effects[0].resource == "a.txt"


def test_partial_patch_records_effect_and_noop_does_not(tmp_path: Path, monkeypatch) -> None:
    """Check successful partial patch persistence and absence of no-op effects"""
    monkeypatch.chdir(tmp_path)
    Path("a.txt").write_text("before\n", encoding="utf-8")
    with use_working_dir(path=str(tmp_path)):
        partial = patch_file(
            call=_call(
                "patch_file",
                {
                    "path": "a.txt",
                    "patches": [
                        {"find": "before", "replace": "after"},
                        {"find": "missing", "replace": "none"},
                    ],
                },
            )
        )
        noop = patch_file(
            call=_call(
                "patch_file", {"path": "a.txt", "patches": [{"find": "absent", "replace": "none"}]}
            )
        )
    assert Path("a.txt").read_text(encoding="utf-8") == "after\n"
    assert partial.status == "error"
    assert partial.data["changed_lines"] > 0
    assert partial.effects[0].kind == "modify"
    assert noop.effects == ()
    assert noop.data["changed_lines"] == 0


def test_tools_are_registered_with_role_policies() -> None:
    """Check that each file tool has its handler and required role restriction"""
    assert (
        READ_TOOL.descriptor.name,
        GREP_TOOL.descriptor.name,
        CREATE_TOOL.descriptor.name,
        PATCH_TOOL.descriptor.name,
    ) == ("read", "grep", "create_file", "patch_file")
    assert READ_TOOL.descriptor.policy.allowed_roles == GREP_TOOL.descriptor.policy.allowed_roles
    assert CREATE_TOOL.descriptor.policy.allowed_roles == frozenset({"implement"})
    assert PATCH_TOOL.descriptor.policy.allowed_roles == frozenset({"implement", "merge"})
