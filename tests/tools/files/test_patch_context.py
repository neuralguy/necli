from pathlib import Path

import pytest

from necli.application.workspace_context import use_working_dir
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.files.create_file import create_file
from necli.infrastructure.tools.files.patch import _build_patch_changes, patch_file
from necli.interfaces.cli.ui.agent import tool_view


@pytest.mark.parametrize(
    ("source", "suffix", "before", "after"),
    [
        (
            "def process(user):\n    if user.active:\n        prepare(user)\n        if user.admin:\n            limit = 10\n            grant(user, limit)\n        save(user)\n",
            ".py",
            ["        if user.admin:"],
            ["            grant(user, limit)"],
        ),
        (
            "if enabled:\n    prepare()\n    response = client.get(\n        url=endpoint,\n        timeout=10,\n        follow_redirects=True,\n    )\n    save(response)\n",
            ".py",
            ["    response = client.get(", "        url=endpoint,"],
            ["        follow_redirects=True,", "    )"],
        ),
        (
            "def normalize(value):\n    value = value.strip()\n    limit = 10\n    return value\n",
            ".py",
            ["def normalize(value):", "    value = value.strip()"],
            ["    return value"],
        ),
        (
            "function process(user) {\n    if (user.active) {\n        prepare(user);\n        if (user.admin) {\n            const limit = 10;\n            grant(user, limit);\n        }\n        save(user);\n    }\n}\n",
            ".ts",
            ["        if (user.admin) {"],
            ["            grant(user, limit);", "        }"],
        ),
        (
            "def broken(:\n    if active:\n        prepare()\n        if admin:\n            limit = 10\n            grant(limit)\n        save()\n",
            ".py",
            ["        if admin:"],
            ["            grant(limit)"],
        ),
    ],
)
def test_patch_context_selects_nearest_enclosing_structure(source, suffix, before, after):
    """Select a compact expression or the nearest enclosing block"""
    changes, changed, added, removed = _build_patch_changes(
        original=source, modified=source.replace("10", "20"), suffix=suffix
    )
    assert len(changes) == 1
    assert (changed, added, removed) == (1, 0, 0)
    assert changes[0]["before_lines"] == before
    assert changes[0]["after_lines"] == after
    assert changes[0]["before_start"] == changes[0]["old_start"] - len(before)
    assert changes[0]["before_new_start"] == changes[0]["new_start"] - len(before)


@pytest.mark.parametrize("expression", [False, True])
def test_large_construct_uses_local_window(expression):
    """Limit single-line context even inside a complete multiline expression"""
    lines = [f"    field_{index}=0," for index in range(17)]

    if expression:
        source = "result = call(\n" + "\n".join(lines) + "\n)\n"
    else:
        lines = [f"    field_{index} = 0" for index in range(17)]
        source = "def process():\n" + "\n".join(lines) + "\n"

    modified = source.replace("field_8", "changed_8")
    changes = _build_patch_changes(original=source, modified=modified, suffix=".py")[0]
    assert changes[0]["before_lines"] == lines[5:8]
    assert changes[0]["after_lines"] == lines[9:12]
    assert changes[0]["old_start"] == changes[0]["new_start"] == 10


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("at_end", [False, True])
def test_insertion_and_deletion_at_file_boundaries(tmp_path: Path, bound_ui_settings, reverse, at_end):
    """Show only the line count for the operation in the terminal preview"""
    original = "import httpx\n"

    if at_end:
        modified = original + "import time\n"
    else:
        modified = "import time\n" + original

    if reverse:
        original, modified = modified, original

    path = tmp_path / "sample.py"
    path.write_text(data=original, encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        result = patch_file(
            call=ToolCall(
                command="",
                tool_name="patch_file",
                args={"path": "sample.py", "patches": [{"find": original, "replace": modified}]},
            )
        )

    assert result.status == "ok"
    assert result.output == "✓ sample.py updated\n  patch 0 - success"
    assert path.read_text(encoding="utf-8") == modified
    changes = result.patch_changes
    assert len(changes) == 1
    assert result.data["changed_lines"] == 0
    assert result.data["added_lines"] + result.data["removed_lines"] == 1
    assert changes[0]["old_lines"] + changes[0]["new_lines"] == ["import time"]
    assert changes[0]["before_start"] >= 1
    assert changes[0]["before_new_start"] >= 1

    rows = tool_view._compact_patch_preview(args={"path": "sample.py"}, result=result)

    if reverse:
        assert result.data["removed_lines"] == 1
        assert rows[0].plain.split(maxsplit=1)[1] == "-1"
    else:
        assert result.data["added_lines"] == 1
        assert rows[0].plain.split(maxsplit=1)[1] == "+1"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_patch_preserves_newline_bytes_across_repeated_patches(tmp_path: Path, newline):
    """Persist both LF and CRLF bytes exactly, including on repeated writes"""
    path = tmp_path / "sample.txt"
    original = newline.join(("first", "second", "third", ""))
    path.write_bytes(original.encode("utf-8"))

    with use_working_dir(path=str(tmp_path)):
        for before, after in (("first", "updated"), ("second", "changed")):
            result = patch_file(
                call=ToolCall(
                    command="",
                    tool_name="patch_file",
                    args={"path": "sample.txt", "patches": [{"find": before, "replace": after}]},
                )
            )
            assert result.status == "ok"

    expected = newline.join(("updated", "changed", "third", ""))
    assert path.read_bytes() == expected.encode("utf-8")


@pytest.mark.parametrize("existed", [False, True])
def test_create_file_preserves_crlf_content(tmp_path: Path, existed):
    """Create and overwrite writes retain caller-supplied CRLF bytes"""
    path = tmp_path / "sample.txt"
    if existed:
        path.write_bytes(b"old\r\n")

    with use_working_dir(path=str(tmp_path)):
        result = create_file(
            call=ToolCall(
                command="",
                tool_name="create_file",
                args={"path": "sample.txt", "content": "first\r\nsecond\r\n"},
            )
        )

    assert result.status == "ok"
    assert path.read_bytes() == b"first\r\nsecond\r\n"


def test_patch_preview_omits_summary_when_all_counts_are_zero():
    """Leave the preview empty when there are no line changes or hunks"""
    result = ToolResult(
        name="patch_file",
        output="",
        status="ok",
        data={"added_lines": 0, "removed_lines": 0, "changed_lines": 0},
    )

    assert tool_view._compact_patch_preview(args={"path": "sample.py"}, result=result) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_insertion_and_deletion_inside_block(reverse):
    """Keep nearby block context for insertion and deletion"""
    original = "if response.ok:\n    data = response.json()\n    return data\n"
    modified = original.replace("    return", "    validate(data)\n    return")

    if reverse:
        original, modified = modified, original

    change = _build_patch_changes(original=original, modified=modified, suffix=".py")[0][0]
    assert change["before_lines"] == ["if response.ok:", "    data = response.json()"]
    assert change["after_lines"] == ["    return data"]
    assert change["old_lines"] + change["new_lines"] == ["    validate(data)"]


@pytest.mark.parametrize(
    ("original", "modified", "suffix"),
    [
        ("# Old comment\nvalue = 1\n", "# New comment\nvalue = 1\n", ".py"),
        (
            'def process():\n    """Old description"""\n    return 1\n',
            'def process():\n    """New description"""\n    return 1\n',
            ".py",
        ),
        ("value = 1\n", "value = 1\n\ndef process():\n    return 2\n", ".py"),
        ('{\n  "timeout": 10\n}\n', '{\n  "timeout": 20\n}\n', ".json"),
        ("before\nold\nafter\n", "before\nnew\nafter\n", ".txt"),
    ],
)
def test_context_free_changes_remain_context_free(original, modified, suffix):
    """Preserve context-free previews for comments, docstrings, declarations and text"""
    changes = _build_patch_changes(original=original, modified=modified, suffix=suffix)[0]
    assert changes

    for change in changes:
        assert change["before_lines"] == []
        assert change["after_lines"] == []


def test_large_change_preserves_every_changed_line():
    """Bound context without truncating a large replacement"""
    before = [f"    before_{index} = 0" for index in range(10)]
    old = [f"    old_{index} = 1" for index in range(40)]
    new = [f"    new_{index} = 2" for index in range(40)]
    after = [f"    after_{index} = 3" for index in range(10)]
    original = "\n".join(["def process():", *before, *old, *after])
    modified = "\n".join(["def process():", *before, *new, *after])
    changes, changed, added, removed = _build_patch_changes(
        original=original, modified=modified, suffix=".py"
    )
    assert (changed, added, removed) == (40, 0, 0)
    assert changes[0]["old_lines"] == old
    assert changes[0]["new_lines"] == new
    assert changes[0]["before_lines"] == before[-6:]
    assert changes[0]["after_lines"] == after[:6]


def test_patch_output_uses_zero_based_labels_for_success_and_errors(tmp_path: Path):
    """Report each attempted patch with its zero-based label and actual outcome"""
    path = tmp_path / "sample.txt"
    path.write_text(data="first\nsecond\nsecond\n", encoding="utf-8")

    with use_working_dir(path=str(tmp_path)):
        result = patch_file(
            call=ToolCall(
                command="",
                tool_name="patch_file",
                args={
                    "path": "sample.txt",
                    "patches": [
                        {"find": "first", "replace": "updated"},
                        {"find": "missing", "replace": "unused"},
                        {"find": "second", "replace": "unused"},
                    ],
                },
            )
        )

    assert result.status == "error"
    assert result.output == (
        "✓ sample.txt updated\n"
        "  patch 0 - success\n"
        "  patch 1 - error: FIND not found in file\n"
        "  patch 2 - error: FIND matched 2 locations in file\n"
        "Patch failed — re-read the affected lines and retry only the failed patches"
    )
    assert path.read_text(encoding="utf-8") == "updated\nsecond\nsecond\n"


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
@pytest.mark.parametrize("separation", [1, 15])
def test_patch_persistence_and_preview(tmp_path: Path, bound_ui_settings, mode, separation):
    """Apply real patches and render adjacent or separate hunks without duplicate context"""
    middle = [f"    middle_{index} = 0" for index in range(separation)]
    lines = [
        "def process():",
        "    before = 0",
        "    first = 10",
        *middle,
        "    second = 10",
        "    return first + second",
    ]
    original = "\n".join(lines) + "\n"
    modified = original.replace("= 10", "= 20")
    path = tmp_path / "sample.py"
    path.write_text(data=original, encoding="utf-8")
    bound_ui_settings.set_value(key="diff.mode", value=mode)

    with use_working_dir(path=str(tmp_path)):
        result = patch_file(
            call=ToolCall(
                command="",
                tool_name="patch_file",
                args={"path": "sample.py", "patches": [{"find": original, "replace": modified}]},
            )
        )

    assert result.status == "ok"
    assert result.output == "✓ sample.py updated\n  patch 0 - success"
    assert path.read_text(encoding="utf-8") == modified
    assert result.data["changed_lines"] == 2
    assert len(result.patch_changes) == 2

    for change in result.patch_changes:
        assert len(change["before_lines"]) + len(change["after_lines"]) <= 6
        assert change["old_lines"] == lines[change["old_start"] - 1:change["old_start"]]
        assert change["new_lines"] == modified.splitlines()[change["new_start"] - 1:change["new_start"]]

    rows = tool_view._compact_patch_preview(args={"path": "sample.py"}, result=result)
    preview = "\n".join(row.plain for row in rows)
    assert rows[0].plain.split(maxsplit=1)[1] == "~2"

    for name in ("first", "second"):
        assert f"{name} = 10" in preview
        assert f"{name} = 20" in preview

    for index in range(separation):
        matching = [row for row in rows if f"middle_{index} = 0" in row.plain]
        assert len(matching) <= 1

    if separation == 1:
        assert "middle_0 = 0" in preview
    else:
        assert "middle_7 = 0" not in preview
