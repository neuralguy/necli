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


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
@pytest.mark.parametrize("width", [60, 100])
def test_git_diff_layout_follows_ui_mode(bound_ui_settings, mode, width):
    """Pair replacements only when the selected layout and pane width allow it"""
    bound_ui_settings.set_value(key="diff.mode", value=mode)
    rows = _render_diff(
        raw="@@ -1,3 +1,4 @@\n same\n-before\n+after\n+extra\n tail\n",
        path="sample.txt", bridge=RichBridge(), width=width, diagnostics=Mock(),
    )
    plain = [Text.from_ansi(text=row).plain for row in rows]
    before = next(index for index, row in enumerate(plain) if "before" in row)
    after = next(index for index, row in enumerate(plain) if "after" in row)

    if mode == "side_by_side" and width >= 72:
        assert before == after
        assert plain[before].index("before") < plain[before].index("after")
        assert sum(row.count("same") for row in plain) == 2
        assert sum(row.count("tail") for row in plain) == 2
    else:
        assert after == before + 1
        assert sum(row.count("same") for row in plain) == 1

    assert sum(row.count("extra") for row in plain) == 1
    assert all(cell_len(text=row) <= width for row in plain)


@pytest.mark.parametrize("marker", ["+", "-"])
@pytest.mark.parametrize("content", ["abcdefghij" * 12, "界" * 80, ""])
def test_side_by_side_wraps_complete_unpaired_source(bound_ui_settings, marker, content):
    """Preserve full one-sided source with blank continuation number gutters"""
    bound_ui_settings.set_value(key="diff.mode", value="side_by_side")
    separator = bound_ui_settings.get(key="symbols.diff_separator")
    rows = _render_diff(
        raw=f"@@ -1 +1 @@\n{marker}{content}\n", path="sample.txt",
        bridge=RichBridge(), width=100, diagnostics=Mock(),
    )
    plain = [Text.from_ansi(text=row).plain for row in rows][1:]
    source = []

    for row in plain:
        left, right = row.split(separator, maxsplit=1)

        if marker == "-":
            source.append(left[4:].rstrip())
            assert right.strip() == ""
        else:
            source.append(right[4:].rstrip())
            assert left.strip() == ""

    assert "".join(source) == content

    for row in plain[1:]:
        left, right = row.split(separator, maxsplit=1)
        assert left[:4].strip() == ""
        assert right[:4].strip() == ""

    assert all(cell_len(text=row) <= 100 for row in plain)


def test_side_by_side_aligns_long_replacements_and_keeps_real_line_numbers(bound_ui_settings):
    """Keep paired source lines aligned with independent three-digit file numbers"""
    bound_ui_settings.set_value(key="diff.mode", value="side_by_side")
    separator = bound_ui_settings.get(key="symbols.diff_separator")
    rows = _render_diff(
        raw="@@ -347,4 +350,4 @@\n same\n-first = old\n-second = old\n+first = new "
        + "long comment " * 30
        + "\n+second=new" + "界" * 100 + "\n tail\n",
        path="sample.toml", bridge=RichBridge(), width=130, diagnostics=Mock(),
    )
    plain = [Text.from_ansi(text=row).plain for row in rows][1:]
    cells = [row.split(separator, maxsplit=1) for row in plain]
    numbered = [(left[:3].strip(), right[:3].strip()) for left, right in cells if left[:3].strip() or right[:3].strip()]
    assert numbered == [("347", "350"), ("348", "351"), ("349", "352"), ("350", "353")]
    first = next(i for i, (left, _) in enumerate(cells) if left[:3] == "348")
    second = next(i for i, (left, _) in enumerate(cells) if left[:3] == "349")
    tail = next(i for i, (left, _) in enumerate(cells) if left[:3] == "350")
    assert second > first + 1
    assert tail > second + 1
    assert cells[first][1][:3] == "351"
    assert cells[second][1][:3] == "352"
    assert "".join(right[6:].rstrip() for _, right in cells[first:second]).replace(" ", "") == (
        "first = new " + "long comment " * 30
    ).replace(" ", "")
    assert "".join(right[6:].rstrip() for _, right in cells[second:tail]) == "second=new" + "界" * 100

    for left, right in cells:
        if not left[:3].strip() and not right[:3].strip():
            assert left[:6].strip() == ""
            assert right[:6].strip() == ""

    assert all(cell_len(text=row) <= 130 for row in plain)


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
