import subprocess
from unittest.mock import Mock

import pytest
from rich.text import Text

from necli.core.models.git import GitFile
from necli.infrastructure.git import GitRepository
from necli.interfaces.cli.commands.menus.git import _highlight_code, _render_diff
from necli.interfaces.cli.ui.rendering import RichBridge


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("lexer", ["html", "python", "text"])
@pytest.mark.parametrize("code", ["", "\n", "\n\n", "\nvalue\n\n", "value"])
def test_git_highlight_preserves_source_rows(lexer, code):
    """Preserve source text and blank rows across syntax highlighters"""
    rendered = _highlight_code(code=code, lexer=lexer, diagnostics=Mock())
    assert rendered.plain == code
    assert len(rendered.split(separator="\n", allow_blank=True)) == len(code.split("\n"))


@pytest.mark.parametrize("path", ["page.html", "sample.py", "sample.txt"])
def test_git_diff_renders_blank_rows_on_both_sides(path):
    """Render blank context, removed, and added rows with their line numbers"""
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


@pytest.mark.parametrize("trailing_blanks", ["", "\n\n"])
def test_git_html_diff_preserves_context_across_pages(tmp_path, trailing_blanks):
    """Preserve HTML diff context and changed lines across paginated results"""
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
    rows = _render_diff(raw=first + second, path="page.html", bridge=RichBridge(), width=100, diagnostics=Mock())
    plain = [Text.from_ansi(text=row).plain for row in rows]
    assert any("const oldValue" in row for row in plain)
    assert any("const newValue" in row for row in plain)
