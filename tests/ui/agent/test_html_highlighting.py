import subprocess
from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text

from necli.core.models.git import GitFile
from necli.core.models.tools import ToolResult
from necli.infrastructure.git import GitRepository
from necli.infrastructure.tools.files.patch import _build_patch_changes
from necli.interfaces.cli.commands.menus.git import _highlight_code, _render_diff
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.syntax import highlight_lines


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("lexer", ["html", "python", "text"])
@pytest.mark.parametrize("code", ["", "\n", "\n\n", "\nvalue\n\n", "value"])
def test_git_highlight_preserves_source_rows(lexer, code):
    """Preserve leading and trailing blank source rows in Git highlighting"""
    rendered = _highlight_code(code=code, lexer=lexer, diagnostics=Mock())
    assert rendered.plain == code
    assert len(rendered.split(separator="\n", allow_blank=True)) == len(code.split("\n"))


@pytest.mark.parametrize("path", ["page.html", "sample.py", "sample.txt"])
def test_git_diff_renders_blank_rows_on_both_sides(path):
    """Render context and added or deleted blank rows without losing diff entries"""
    raw = "@@ -1,4 +1,4 @@\n \n-old\n-\n+new\n+\n \n"
    rows = _render_diff(raw=raw, path=path, bridge=RichBridge(), width=100, diagnostics=Mock())
    plain = [Text.from_ansi(text=row).plain for row in rows]
    assert len(rows) == len(raw.splitlines())
    assert "1 1" in plain[1]
    assert "- old" in plain[2]
    assert "3" in plain[3] and "- " in plain[3]
    assert "+ new" in plain[4]
    assert "3" in plain[5] and "+ " in plain[5]
    assert "4 4" in plain[6]


def test_html_highlight_preserves_context_and_blank_rows():
    """Preserve JavaScript tokens and empty rows inside an HTML script"""
    console = Console()
    rows = highlight_lines(lines=["const value = 1;", "", "</script>", "<p>text</p>"], lexer="html", prefix="<script>\n")
    javascript = highlight_lines(lines=["const value = 1;"], lexer="javascript")[0]
    assert [row.plain for row in rows] == ["const value = 1;", "", "</script>", "<p>text</p>"]
    assert rows[0].get_style_at_offset(console=console, offset=0).color == javascript.get_style_at_offset(console=console, offset=0).color
    assert rows[3].get_style_at_offset(console=console, offset=0).color != javascript.get_style_at_offset(console=console, offset=0).color


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
def test_patch_inside_script_uses_saved_context(bound_ui_settings, mode):
    """Render isolated HTML patch rows using their original source context"""
    original = "<html>\n<script>\n" + "\n".join(f"// context {index}" for index in range(20)) + "\nconst oldValue = 1;\n</script>\n</html>\n"
    modified = original.replace("oldValue", "newValue")
    changes = _build_patch_changes(original=original, modified=modified, suffix=".html")[0]
    assert "<script>" in changes[0]["old_prefix"]
    assert changes[0]["before_lines"] == []
    bound_ui_settings.set_value(key="diff.mode", value=mode)
    rows = tool_view._compact_patch_preview(args={"path": "page.html"}, result=ToolResult(name="patch_file", status="ok", output="saved", patch_changes=changes))
    console = Console(width=160)
    expected = highlight_lines(lines=["const oldValue = 1;"], lexer="javascript")[0].get_style_at_offset(console=console, offset=0).color

    for token in ("const oldValue", "const newValue"):
        row = next(row for row in rows if token in row.plain)
        assert row.get_style_at_offset(console=console, offset=row.plain.index(token)).color == expected


@pytest.mark.parametrize(("tag", "lexer", "line"), [("script", "javascript", "const value = 1;"), ("style", "css", "body { color: red; }")])
def test_unclosed_embedded_block_keeps_language(tag, lexer, line):
    """Highlight embedded code after a comment without requiring a closing tag"""
    console = Console()
    rows = highlight_lines(lines=[line], lexer="html", prefix=f"<{tag}>\n/* comment */\n")
    expected = highlight_lines(lines=[line], lexer=lexer)[0]
    assert rows[0].get_style_at_offset(console=console, offset=0).color == expected.get_style_at_offset(console=console, offset=0).color


def test_patch_sides_keep_independent_html_states():
    """Render a tag change without sharing old and new lexer states"""
    changes = _build_patch_changes(original="<script>\nconst value = 1;\n</script>", modified="<div>\nconst value = 2;\n</div>", suffix=".html")[0]
    rows = tool_view._compact_patch_preview(args={"path": "page.html"}, result=ToolResult(name="patch_file", status="ok", output="saved", patch_changes=changes))
    console = Console()
    row = next(row for row in rows if "const value = 2;" in row.plain)
    expected = highlight_lines(lines=["<div>", "const value = 2;", "</div>"], lexer="html")[1]
    assert row.get_style_at_offset(console=console, offset=row.plain.index("const")).color == expected.get_style_at_offset(console=console, offset=0).color


def test_create_file_highlights_script_as_a_block():
    """Render JavaScript inside a newly created HTML file"""
    rows = tool_view._compact_preview_content(tool_name="create_file", args={"path": "page.htm", "content": "<script>\nconst value = 1;\n</script>"}, result=None)
    console = Console()
    rendered = "".join(RichBridge().to_ansi(renderable=row, width=100) for row in rows)
    row = Text.from_ansi(text=rendered)
    expected = highlight_lines(lines=["const value = 1;"], lexer="javascript")[0]
    assert row.get_style_at_offset(console=console, offset=row.plain.index("const")).color == expected.get_style_at_offset(console=console, offset=0).color


@pytest.mark.parametrize("trailing_blanks", ["", "\n\n"])
def test_git_html_diff_preserves_context_across_pages(tmp_path, trailing_blanks):
    """Exercise real Git pagination and ANSI rendering for a distant script edit"""
    subprocess.run(args=["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)

    for key, value in (("user.name", "Test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
        subprocess.run(args=["git", "-C", str(tmp_path), "config", key, value], check=True, capture_output=True)

    path = tmp_path / "page.html"
    original = "<script>\n" + "\n".join(f"// context {index}" for index in range(520)) + "\nconst oldValue = 1;\n</script>\n" + trailing_blanks
    path.write_text(data=original, encoding="utf-8")
    subprocess.run(args=["git", "-C", str(tmp_path), "add", "."], check=True, capture_output=True)
    subprocess.run(args=["git", "-C", str(tmp_path), "commit", "-qm", "Initial"], check=True, capture_output=True)
    path.write_text(data=original.replace("oldValue", "newValue"), encoding="utf-8")
    repo = GitRepository()
    first = repo.file_diff(workdir=str(tmp_path), file=GitFile(path="page.html"))
    second = repo.file_diff(workdir=str(tmp_path), file=GitFile(path="page.html"), offset=len(first.splitlines()))
    assert " <script>" in first
    assert "+const newValue" in second
    partial_rows = _render_diff(raw=first, path="page.html", bridge=RichBridge(), width=100, diagnostics=Mock())
    assert partial_rows
    rows = _render_diff(raw=first + second, path="page.html", bridge=RichBridge(), width=100, diagnostics=Mock())
    console = Console(file=StringIO())
    expected = highlight_lines(lines=["const oldValue = 1;"], lexer="javascript")[0].get_style_at_offset(console=console, offset=0).color

    for token in ("const oldValue", "const newValue"):
        row = next(Text.from_ansi(text=row) for row in rows if token in Text.from_ansi(text=row).plain)
        assert row.get_style_at_offset(console=console, offset=row.plain.index(token)).color == expected
