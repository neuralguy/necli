from unittest.mock import Mock

import pytest
from rich.cells import cell_len
from rich.text import Text

from necli.interfaces.cli.commands.menus.git import _render_diff
from necli.interfaces.cli.ui.rendering import RichBridge

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("marker", ["+", "-", " "])
@pytest.mark.parametrize("content", ["abcdefghijklmnopqrstuvwxyz" * 4, "界" * 40])
@pytest.mark.parametrize("width", [16, 40])
def test_git_diff_wraps_complete_source(marker, content, width):
    """Preserve long source lines and blank continuation gutters within terminal width"""
    rows = _render_diff(
        raw=f"@@ -1 +1 @@\n{marker}{content}\n",
        path="sample.txt",
        bridge=RichBridge(),
        width=width,
        diagnostics=Mock(),
    )
    plain = [Text.from_ansi(text=row).plain for row in rows]
    source_start = next(index for index, row in enumerate(plain) if "1" in row[:4])
    source = plain[source_start:]
    assert len(source) > 1
    assert "".join(row[4:].strip() for row in source).removeprefix(marker).strip() == content
    assert all(cell_len(row) <= width for row in plain)
    assert all(row[:4] == "    " for row in source[1:])
    assert "1" in source[0][:4]


def test_git_diff_wraps_metadata_without_truncation():
    """Preserve metadata that is longer than the available terminal width"""
    content = "diff --git a/" + "long_path/" * 12
    rows = _render_diff(
        raw=content,
        path="sample.txt",
        bridge=RichBridge(),
        width=24,
        diagnostics=Mock(),
    )
    plain = [Text.from_ansi(text=row).plain for row in rows]
    assert len(plain) > 1
    assert "".join(row[4:] for row in plain).replace(" ", "") == content.replace(" ", "")
    assert all(cell_len(row) <= 24 for row in plain)
