from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("content", "expected_lines"),
    [
        ("first\n\n\nlast\n", ["first", "", "", "last"]),
        ("\nfirst\n", ["", "first"]),
        ("first\n\n", ["first", ""]),
        ("\n", [""]),
    ],
)
def test_create_file_preview_preserves_blank_lines(monkeypatch, expanded, content, expected_lines):
    """Preserve actual blank source rows and their line numbers in both preview modes"""
    monkeypatch.setattr(tool_view, "_preview_limit", lambda: 20)
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        preview = tool_view._compact_preview_content(
            tool_name="create_file",
            args={"path": "example.py", "content": content},
            result=ToolResult(name="create_file", status="ok", output="Created"),
        )

    assert preview is not None
    assert len(preview) == len(expected_lines) + 1

    for index, (row, text) in enumerate(zip(preview[1:], expected_lines, strict=True), start=1):
        rendered = "".join(segment.text for segment in row.segments)
        assert rendered.rstrip() == f"    {index} {text}".rstrip()


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("tool_name", "mode", "width", "custom_theme", "side_by_side"),
    [
        ("create_file", "inline", 40, False, False),
        ("create_file", "inline", 40, True, False),
        ("patch_file", "inline", 40, True, False),
        ("patch_file", "side_by_side", 40, False, False),
        ("patch_file", "side_by_side", 40, True, True),
        ("patch_file", "side_by_side", 82, False, True),
        ("patch_file", "side_by_side", 83, True, True),
    ],
)
def test_file_tool_output_aligns_with_summary_and_leaves_right_margin(
    bound_ui_settings, monkeypatch, tool_name, mode, width, custom_theme, side_by_side, expanded,
):
    """Render numbered source and wrapped rows within the requested terminal margins"""
    bound_ui_settings.set_value(key="diff.mode", value=mode)
    output = StringIO()
    console = Console(file=output, width=width, force_terminal=True, color_system="truecolor")
    monkeypatch.setattr(target=tool_view, name="console", value=console)
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: console.print(renderable))
    source = "x" * 57
    args = {"path": "example.txt"}
    result = ToolResult(name=tool_name, status="ok", output="Saved")

    if custom_theme:
        bound_ui_settings.set_value(key="symbols.summary_prefix", value="🔧 ")
        bound_ui_settings.set_value(key="spacing.tool_summary_indent", value=3)
        bound_ui_settings.set_value(key="spacing.tool_summary_gap", value=2)
        bound_ui_settings.set_value(key="spacing.file_preview_line_number_gap", value=3)
        bound_ui_settings.set_value(key="spacing.file_preview_right_margin", value=7)
        bound_ui_settings.set_value(key="limits.patch_side_by_side_min_width", value=36)
        summary_prefix, indent, number_gap, right_margin = "   🔧  ", 7, 3, 7
    else:
        summary_prefix, indent, number_gap, right_margin = "  ⎿ ", 4, 1, 4

    if tool_name == "create_file":
        args["content"] = source
    else:
        result.data["changed_lines"] = 1
        result.patch_changes = [{"old_lines": ["y" * 57], "new_lines": [source]}]

    with use_cli_projection(projection=CliAgentProjection()):
        tool_view.set_expanded_preview(active=expanded)
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name=tool_name, args=args),
            result=result,
        )

    rendered = output.getvalue()
    _, summary, *rows = Text.from_ansi(text=rendered).plain.splitlines()
    assert summary.startswith(summary_prefix)
    source_start = indent + 1 + number_gap
    assert rows[0][:source_start] == f"{' ' * indent}1{' ' * number_gap}"
    assert rows[0][source_start] != " "
    assert (bound_ui_settings.get(key="symbols.diff_separator") in rows[0]) == side_by_side
    assert len(rows) > 1
    assert "".join(rows).count("x") == len(source)
    assert all(len(row) == width - right_margin for row in rows)
    assert "\x1b[0K" not in rendered


def test_shell_failure_preserves_full_error_in_store_and_compact_summary(monkeypatch):
    """Retain full diagnostic text while showing the first line in compact output"""
    rendered = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "pytest -q"}),
            result=ToolResult(name="shell", status="error", exit_code=1, output="stdout\n[stderr]\nFAILED test_cancel\n2 failed", elapsed=0.1),
        )

    output = StringIO()
    Console(file=output, width=80).print(rendered[0])
    assert "exit 1" in output.getvalue()
    assert "stdout" in output.getvalue()
    assert "FAILED test_cancel" not in output.getvalue()
    assert projection.render_store.items[0].payload["result"]["output"] == "stdout\n[stderr]\nFAILED test_cancel\n2 failed"


def test_show_command_stores_subtitle_and_renders_skipped(monkeypatch):
    """Verify command rendering preserves its subtitle and skipped status"""
    rendered = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_command(cmd="echo result", subtitle="Skipped by user")

    output = StringIO()
    Console(file=output, width=80).print(rendered[0])

    assert projection.render_store.items[0].payload["subtitle"] == "Skipped by user"
    assert "skipped" in output.getvalue()


def test_show_tool_combined_stores_subtitle(monkeypatch):
    """Verify compact tool rendering preserves the subtitle in its stored event"""
    monkeypatch.setattr(tool_view, "print_block", lambda renderable: None)
    projection = CliAgentProjection()
    call = ToolCall(command="echo result", args={"command": "echo result"})
    result = ToolResult(name="shell", status="ok", output="result", command="echo result")

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(call=call, result=result, subtitle="Shell")

    assert projection.render_store.items[0].payload["subtitle"] == "Shell"


@pytest.mark.parametrize("status", ["ok", "error"])
def test_subagent_tool_block_shows_role_and_label(monkeypatch, status: str) -> None:
    """Render delegation with its label instead of its prompt and preserve failure details"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()
    label = "Inspect compression"
    description = "Разведка в проекте /home/timon/Programming/MyProjects/poligon/scout-helper/1/with"
    result = ToolResult(
        name="subagent",
        status=status,
        output="Started subagent run agent in background",
    )

    if status == "error":
        result.output = "Delegation failed"

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(
                command="",
                tool_name="subagent",
                args={
                    "role": "scout",
                    "label": label,
                    "prompt": f"\n{description}\n\nЗадача, которую предстоит реализовать",
                },
            ),
            result=result,
        )

    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=160).print(renderable)

    text = output.getvalue()
    assert len(rendered) == 1
    assert "Subagent(scout)" in text
    assert "Started subagent" not in text
    assert "Задача, которую предстоит реализовать" not in text
    assert description not in text

    if status == "ok":
        assert text.count(label) == 1
        assert label in text
    else:
        assert "Delegation failed" in text
        assert label not in text


@pytest.mark.parametrize("status", ["ok", "error"])
def test_plan_tool_result_omits_static_block(monkeypatch, status: str) -> None:
    """Omit plan result blocks and their static render events"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="plan", tool_name="plan", args={"action": "update"}),
            result=ToolResult(name="plan", status=status, output="Plan updated"),
        )

    assert not rendered
    assert not projection.render_store.items


@pytest.mark.parametrize("skipped", [False, True])
def test_plan_tool_command_omits_static_block(monkeypatch, skipped: bool) -> None:
    """Omit plan command blocks including skipped calls"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_command(
            cmd="plan", tool_name="plan", args={"action": "update"}, skipped=skipped,
        )

    assert not rendered
    assert not projection.render_store.items


def test_unknown_tool_renders_without_process_wide_registry(monkeypatch) -> None:
    """Render an unknown tool without relying on a global registry binding"""
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    call = ToolCall(command="lookup", tool_name="fresh_lookup", args={})
    result = ToolResult(
        name="fresh_lookup", status="ok", output="generic-render-marker", command="lookup"
    )
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(call=call, result=result)

    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=80).print(renderable)

    assert "Fresh Lookup" in output.getvalue()
    assert "generic-render-marker" in output.getvalue()


def test_rendering_dependencies_remain_scoped_to_the_active_shell_and_run():
    """Two concurrent projections do not borrow localization or counters."""
    from types import SimpleNamespace

    from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
    from necli.interfaces.cli.ui.dependencies import UiDependencies
    from necli.interfaces.shared.localization import Localization

    def scoped(language, tokens):
        settings = SimpleNamespace(
            get=lambda *, key, default=None: language if key == "language" else default
        )
        ui = UiDependencies(
            settings=settings,
            localization=Localization(settings=settings),
            display=SimpleNamespace(),
        )
        projection = CliAgentProjection()
        projection.context = SimpleNamespace(
            token_counter=SimpleNamespace(count=lambda **kwargs: tokens)
        )
        return SimpleNamespace(ui=ui), projection

    first_shell, first_projection = scoped("en", 11)
    second_shell, second_projection = scoped("ru", 29)
    first_token = bind_shell(shell=first_shell)
    try:
        with use_cli_projection(projection=first_projection):
            first_ui, first_counter = tool_view._render_dependencies()
            assert first_counter.count(text="something") == 11
            second_token = bind_shell(shell=second_shell)
            try:
                with use_cli_projection(projection=second_projection):
                    second_ui, second_counter = tool_view._render_dependencies()
                    assert second_counter.count(text="something") == 29
                    assert second_ui.localization.get_lang() == "ru"
            finally:
                reset_shell(token=second_token)
            assert tool_view._render_dependencies()[0] is first_ui
            assert first_ui.localization.get_lang() == "en"
            assert first_counter.count(text="something") == 11
    finally:
        reset_shell(token=first_token)


def test_tool_result_rendering_without_optional_tokenizer(monkeypatch):
    """Optional tokenizer must not crash an otherwise successful tool render."""
    assert tool_view._RenderTokenCounter().count(text="hello") == 2
    captured = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: captured.append(renderable))
    projection = CliAgentProjection()
    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="echo hello", tool_name="shell", args={"command": "echo hello"}),
            result=ToolResult(name="shell", status="ok", output="hello", command="echo hello"),
        )
    assert captured
    assert projection.render_store.items[0].payload["result"]["output"] == "hello"
