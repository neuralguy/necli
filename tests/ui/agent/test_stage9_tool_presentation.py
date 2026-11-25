from pathlib import Path

import pytest
from rich.console import Console
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.renderer_primitives import wrap_styled_text
from necli.interfaces.cli.ui.agent.tool_read_model import (
    compact_content,
    format_path_for_title,
    prepare_display_args,
    relative_display_path,
    tool_title_arg,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    compact_summary_line,
    compact_title_text,
    format_elapsed,
)
from necli.interfaces.cli.ui.agent.tool_view import (
    _compact_preview_content,
    _render_dependencies,
    _show_tool_compact,
)


def test_read_model_derives_path_and_argument_values(tmp_path: Path) -> None:
    """Verify read-model helpers use explicit workdir and compaction inputs"""
    source_path = tmp_path / "nested" / "file.txt"
    source_path.parent.mkdir()
    source_path.touch()

    assert relative_display_path(path=str(source_path), workdir=str(tmp_path)) == "nested/file.txt"
    assert (
        format_path_for_title(
            path=[str(source_path)],
            workdir=str(tmp_path),
            pluralize=lambda *, count, singular, plural: plural,
        )
        == "nested/file.txt"
    )
    assert (
        format_path_for_title(
            path=["one", "two"],
            workdir=str(tmp_path),
            pluralize=lambda *, count, singular, plural: f"{count} {plural}",
        )
        == "2 2 files"
    )
    assert tool_title_arg(tool_name="read") == "path"
    assert compact_content(text="\n".join(str(index) for index in range(10)), head=2, tail=0) == (
        "0\n1\n\n… 8 lines\n\n"
    )
    assert compact_content(text="\n".join(str(index) for index in range(10)), head=2, tail=2) == (
        "0\n1\n\n… 6 lines\n\n8\n9"
    )
    assert (
        prepare_display_args(
            args={"content": "one\ntwo\nthree\nfour\nfive"},
            expanded=False,
            head=1,
            tail=1,
        )["content"]
        == "one\n\n… 3 lines\n\nfive"
    )


@pytest.mark.parametrize("expanded", [False, True])
def test_session_search_query_in_title(bound_ui_settings, expanded):
    """Render the session search query in parentheses through the shared title pipeline"""
    title = compact_title_text(
        tool_name="search_sessions", args={"query": "прошлое решение", "date_from": "2026-10-01"},
        workdir="/tmp", display_metadata=lambda *, tool_name: ("Search sessions", "cyan"),
        format_path=lambda *, path, workdir: "", title_arg=tool_title_arg,
        expanded=lambda *, block_name: expanded,
        link_style=lambda *, raw_path, base_color: base_color,
        ui=_render_dependencies()[0],
    )

    assert title.plain == "Search sessions(прошлое решение)"
    console = Console(record=True, width=100, color_system=None)
    console.print(title)
    assert "Search sessions(прошлое решение)" in console.export_text()




def test_relative_display_path_propagates_derivation_errors(monkeypatch) -> None:
    """Verify path derivation failures are not hidden by the read model"""

    def fail_relpath(path, start):
        raise OSError("unavailable")

    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.tool_read_model.os.path.relpath", fail_relpath
    )

    try:
        relative_display_path(path="/tmp/file", workdir="/tmp")
    except OSError as error:
        assert str(error) == "unavailable"
    else:
        raise AssertionError("path derivation error was swallowed")


def test_tool_renderer_builds_titles_summaries_and_duration_boundaries(bound_ui_settings) -> None:
    """Verify compact tool rendering across title, summary, and duration cases"""
    title = compact_title_text(
        tool_name="shell",
        args={"command": "pytest -q"},
        workdir="/tmp",
        display_metadata=lambda *, tool_name: ("Shell", "cyan"),
        format_path=lambda *, path, workdir: "",
        title_arg=lambda *, tool_name: None,
        expanded=lambda *, block_name: False,
        link_style=lambda *, raw_path, base_color: f"bold {base_color}",
        status_icon="✓",
        status_color="green",
        ui=_render_dependencies()[0],
    )

    assert title.plain == "Shell(pytest -q)  ✓"
    assert (
        compact_summary_line(
            tool_name="shell",
            args={},
            result=None,
            cmd="pytest -q\nnext",
            workdir="/tmp",
            relative_path=lambda *, path, workdir: path,
            ui=_render_dependencies()[0],
            token_counter=type("Counter", (), {"count": lambda self, **kw: 0})(),
        )
        == "pytest -q"
    )
    assert format_elapsed(elapsed=0.049, localization=_render_dependencies()[0].localization) == ""
    assert format_elapsed(
        elapsed=0.05, localization=_render_dependencies()[0].localization
    ).startswith(" ")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"label": "Inspect compression", "prompt": "Long task instructions"}, "Inspect compression"),
        ({"label": "", "prompt": "Long task instructions"}, ""),
        ({"prompt": "Long task instructions"}, ""),
    ],
)
def test_subagent_summary_displays_label_without_prompt(args: dict, expected: str) -> None:
    """Verify compact subagent summaries use the label without exposing task instructions"""
    ui, token_counter = _render_dependencies()

    assert compact_summary_line(
        tool_name="subagent",
        args=args,
        result=None,
        cmd="",
        workdir="/tmp",
        relative_path=relative_display_path,
        ui=ui,
        token_counter=token_counter,
    ) == expected


def test_phased_subagent_static_block(bound_ui_settings, monkeypatch) -> None:
    """Render planned phase workers below the unchanged tool heading"""
    blocks = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.tool_view.print_block",
        lambda *, renderable: blocks.append(renderable),
    )
    args = {
        "phases": [
            {"name": "Inspect", "tasks": [{"role": "scout"}, {"role": "scout"}]},
            {"name": "Build", "tasks": [{"role": "verify"}, {}]},
        ],
    }
    call = ToolCall(command="", id="phase-call", tool_name="subagent", args=args)
    result = ToolResult(name="subagent", status="ok", output="Started")
    _show_tool_compact(call=call, result=result, cmd="", tool_name="subagent", args=args)
    console = Console(record=True, width=100, color_system=None)
    console.print(*blocks)
    lines = console.export_text().splitlines()

    assert "Subagent" in lines[0] and "✓" in lines[0]
    assert lines[1:] == ["  ├ Inspect · 2⌕ · 0⚒ · 0✓", "  └ Build · 0⌕ · 1⚒ · 1✓"]
    assert _compact_preview_content(tool_name="subagent", args={"phases": []}, result=result) is None
    assert _compact_preview_content(tool_name="subagent", args={"label": "Solo"}, result=result) is None


def test_subagent_phase_default_name(bound_ui_settings) -> None:
    """Keep unnamed phase numbering consistent with task construction"""
    rows = _compact_preview_content(
        tool_name="subagent", args={"phases": [{"tasks": [{}]}]}, result=None,
    )

    assert [row.plain for row in rows] == ["  └ Phase 1 · 0⌕ · 1⚒ · 0✓"]


def test_compact_summary_uses_configured_width(bound_ui_settings) -> None:
    """Verify compact tool summaries apply the configured visible width"""
    ui, token_counter = _render_dependencies()
    ui.settings.set_value(key="limits.tool_summary_output_width", value=5)

    assert compact_summary_line(
        tool_name="shell",
        args={},
        result=None,
        cmd="abcdefgh",
        workdir="/tmp",
        relative_path=relative_display_path,
        ui=ui,
        token_counter=token_counter,
    ) == "abcd…"


def test_renderer_primitives_wrap_styled_text() -> None:
    """Verify shared wrapping preserves visible styled text"""
    wrapped = wrap_styled_text(text=Text("alpha beta"), width=5, console=Console(width=5))

    assert [line.plain for line in wrapped] == ["alpha", "beta"]
