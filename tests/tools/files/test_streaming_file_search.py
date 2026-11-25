import os
import tracemalloc
from io import StringIO
from pathlib import Path

import pytest

from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.files.grep import execute_grep
from necli.infrastructure.tools.files.read import TOOL


def test_search_prunes_excluded_directories_before_scanning(tmp_path, monkeypatch):
    """Never enumerate dependency or hidden directory contents"""
    for name in ("node_modules", ".git", "target", "src"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "source.txt").write_text(data="needle\n", encoding="utf-8")

    scandir = os.scandir

    def checked_scandir(path):
        """Reject entry into excluded subtrees"""
        assert Path(path).name not in {"node_modules", ".git", "target"}
        return scandir(path=path)

    monkeypatch.setattr(target=os, name="scandir", value=checked_scandir)
    result = execute_grep(call=ToolCall(command="grep", tool_name="grep", args={
        "path": str(tmp_path), "pattern": "needle", "case_sensitive": True,
        "max_results": 10,
    }))
    assert result.status == "ok"
    assert result.data["matches"] == 1
    assert "src/source.txt:\n  Line 1: needle" in result.output


@pytest.mark.parametrize(
    ("pattern", "error"),
    [
        (r"^needle[[:space:]]+end$", "Possible nested set at position 8"),
        (r"[a&&b]", "Possible set intersection at position 2"),
        (r"[", "unterminated character set at position 0"),
    ],
)
def test_search_returns_regex_diagnostics_as_tool_errors(tmp_path, pattern, error, recwarn):
    """Return compiler diagnostics without emitting runtime warnings"""
    path = tmp_path / "source.txt"
    path.write_text(data="needle end\n", encoding="utf-8")
    result = execute_grep(call=ToolCall(command="grep", tool_name="grep", args={
        "path": str(path), "pattern": pattern, "case_sensitive": True,
        "max_results": 10,
    }))
    assert result.status == "error"
    assert result.exit_code == 1
    assert result.output == f"Invalid regular expression: {error}"
    assert list(recwarn) == []


@pytest.mark.parametrize("mask", [r"nested\*.TXT", "nested/*.TXT"])
def test_search_include_normalizes_windows_separators_case_insensitively(tmp_path, mask):
    """Match Windows-style include masks on portable POSIX paths"""
    path = tmp_path / "nested" / "source.txt"
    path.parent.mkdir()
    path.write_text(data="needle\n", encoding="utf-8")
    result = execute_grep(call=ToolCall(command="grep", tool_name="grep", args={
        "path": str(tmp_path), "include": mask, "pattern": "needle",
        "case_sensitive": True, "max_results": 10,
    }))
    assert result.status == "ok"
    assert result.data["matches"] == 1
    assert "nested/source.txt:" in result.output


def test_search_matches_whitespace_and_escaped_brackets(tmp_path):
    """Keep valid Python character classes and bracket escapes searchable"""
    path = tmp_path / "source.txt"
    path.write_text(data="needle [end]\nneedlex[end]\n", encoding="utf-8")
    result = execute_grep(call=ToolCall(command="grep", tool_name="grep", args={
        "path": str(path), "pattern": r"^needle\s+\[end\]$", "case_sensitive": True,
        "max_results": 10,
    }))
    assert result.status == "ok"
    assert result.data["matches"] == 1
    assert result.output == "1 matches:\nsource.txt:\n  Line 1: needle [end]"


def test_search_stops_reading_when_match_limit_is_reached(tmp_path, monkeypatch):
    """Return the first match without consuming remaining source lines"""
    path = tmp_path / "source.txt"
    path.touch()

    class FirstLineOnly(StringIO):
        """Fail if searching continues after the requested match"""

        def __next__(self):
            """Permit only the first physical source line"""
            assert self.tell() == 0
            return super().__next__()

    def open_source(self, **kwargs):
        """Provide a source that rejects unnecessary reads"""
        assert self == path
        return FirstLineOnly(initial_value="needle\nnot needed\n")

    monkeypatch.setattr(target=Path, name="open", value=open_source)
    result = execute_grep(call=ToolCall(command="grep", tool_name="grep", args={
        "path": str(path), "pattern": "needle", "case_sensitive": True,
        "max_results": 1,
    }))
    assert result.status == "ok"
    assert result.data["matches"] == 1
    assert result.output == "1 matches (limited):\nsource.txt:\n  Line 1: needle"


def test_ranged_text_read_does_not_retain_the_entire_source(tmp_path):
    """Keep peak read allocations below the size of the source file"""
    path = tmp_path / "large.txt"
    path.write_text(data=("x" * 100 + "\n") * 50000, encoding="utf-8")
    tracemalloc.start()

    try:
        result = TOOL.handler(call=ToolCall(command="read", tool_name="read", args={
            "path": str(path), "offset": 24999, "limit": 1,
        }))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.output == f"Read file {path}, 1 lines of 50000:\n25000: {'x' * 100}"
    assert peak < 1000000


@pytest.mark.parametrize("text", ["", "a\n", "a\n\nb", "a\r\nb\rc", "a\u2028b\nc"])
@pytest.mark.parametrize("offset,limit", [(0, 1000), (0, 1), (1, 1)])
def test_text_read_preserves_newlines_and_line_numbering(tmp_path, text, offset, limit):
    """Preserve full content and splitlines numbering for ranged reads"""
    path = tmp_path / "source.txt"
    path.write_text(data=text, encoding="utf-8")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.splitlines()
    result = TOOL.handler(call=ToolCall(command="read", tool_name="read", args={
        "path": str(path), "offset": offset, "limit": limit,
    }))

    if lines and offset >= len(lines):
        assert result.status == "error"
        assert result.output.endswith(f"Line offset {offset} is out of bounds for {len(lines)} lines")
        return

    if not lines:
        assert result.output == f"Read file {path}, 0 lines:"
    else:
        start = offset + 1
        end = min(offset + limit, len(lines))

        if offset == 0 and end == len(lines):
            header = f"Read file {path}, lines {start}-{end}:"
        else:
            header = f"Read file {path}, {end - offset} lines of {len(lines)}:"

        body = "\n".join(f"{index}: {lines[index - 1]}" for index in range(start, end + 1))
        assert result.output == f"{header}\n{body}"
