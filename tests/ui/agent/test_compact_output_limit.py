from io import StringIO

import pytest
from rich.console import Console, Group
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import replay, tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.renderer_primitives import HiddenLines, limit_tool_output
from necli.interfaces.cli.ui.configuration import i18n

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("length", [999, 1000, 1001])
@pytest.mark.parametrize("width", [40, 120])
def test_character_boundary_ignores_ansi_and_wrapped_newlines(length, width):
    """Count Unicode text without ANSI styles or terminal wrapping"""
    source = "я" * length
    rows = [Text.from_ansi(text=f"\x1b[31m{source}\x1b[0m")]
    output = StringIO()
    console = Console(file=output, width=width)
    limited = limit_tool_output(rows=rows, max_chars=1000, console=console)

    if length > 1000:
        assert isinstance(limited[-1], HiddenLines)
        assert limited[-1].count == 1
        console.print(Group(*limited[:-1]))
        assert output.getvalue().replace("\n", "") == source[:1000]
    else:
        assert limited is rows
        console.print(Group(*limited))
        assert output.getvalue().replace("\n", "") == source


@pytest.mark.parametrize("max_chars, expected_hidden", [(10, 9), (15, 9), (30, 7)])
@pytest.mark.parametrize("hint_first", [False, True])
def test_character_limit_combines_wrapped_and_already_hidden_lines(max_chars, expected_hidden, hint_first):
    """Include partial rows and previously omitted lines in one expansion count"""
    hint = HiddenLines(count=7)
    rows = [Text(text="abcdefghij" * 3)]

    if hint_first:
        rows.insert(0, hint)
    else:
        rows.append(hint)

    output = StringIO()
    console = Console(file=output, width=10)
    limited = limit_tool_output(rows=rows, max_chars=max_chars, console=console)
    hints = [row for row in limited if isinstance(row, HiddenLines)]
    assert len(hints) == 1
    assert hints[0].count == expected_hidden

    if max_chars == 30:
        assert limited is rows


@pytest.mark.parametrize("language", ["en", "ru"])
def test_hidden_line_hint_uses_localized_count(monkeypatch, language):
    """Show the localized count for all compact truncation hints"""
    monkeypatch.setattr(target=i18n, name="get_lang", value=lambda: language)
    output = StringIO()
    Console(file=output, width=100).print(HiddenLines(count=23))
    assert output.getvalue().strip() == i18n.t(key="compact.more_lines", n=23)


@pytest.mark.parametrize("tool_name", ["shell", "create_file", "patch_file"])
def test_compact_result_limits_content_and_keeps_original(monkeypatch, tool_name):
    """Apply one shared character budget to plain and structured result previews"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    content = "я" * 1500 + "RESULT_END"
    args = {"command": "produce-output"}
    result = ToolResult(name=tool_name, status="ok", output=content)

    if tool_name == "create_file":
        args = {"path": "example.txt", "content": content}
    elif tool_name == "patch_file":
        args = {"path": "example.txt"}
        result.patch_changes = [{"old_lines": [], "new_lines": [content]}]

    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(call=ToolCall(command="", tool_name=tool_name, args=args), result=result)

    output = StringIO()
    console = Console(file=output, width=80)
    console.print(rendered[0])
    visible = output.getvalue()
    assert 0 < visible.count("я") < 1000
    assert "RESULT_END" not in visible
    assert "ctrl+o" in visible.lower()
    assert projection.render_store.items[0].payload["result"]["output"] == content
    assert result.output == content


@pytest.mark.parametrize("line_count", [1, 6])
def test_shell_preserves_line_limit_and_expands_saved_result(monkeypatch, line_count):
    """Replay the full saved shell result after clipping by characters or rows"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    lines = [f"record-{index}-" + "я" * 1200 for index in range(line_count)]
    content = "\n".join(lines) + "RESULT_END"
    result = ToolResult(name="shell", status="ok", output=content)
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "produce-output"}), result=result,
        )
        item = projection.render_store.items[0]
        tool_view.set_expanded_preview(active=True)
        tool_view.set_replay_active(active=True)
        replay._replay_item(
            item=item, show_tool_combined=tool_view.show_tool_combined,
            show_command=tool_view.show_command, render_md_panel=tool_view.render_md_panel,
        )

    compact = StringIO()
    expanded = StringIO()
    Console(file=compact, width=100).print(rendered[0])
    Console(file=expanded, width=100).print(rendered[1])
    assert "RESULT_END" not in compact.getvalue()
    assert "RESULT_END" in expanded.getvalue()
    assert expanded.getvalue().count("я") == content.count("я")
    assert len(projection.render_store.items) == 1
    assert item.payload["result"]["output"] == content


def test_shell_line_budget_remains_independent(monkeypatch):
    """Keep the existing leading-row limit when the character budget is not reached"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()
    content = "\n".join(f"record-{index}" for index in range(6))

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "produce-output"}),
            result=ToolResult(name="shell", status="ok", output=content),
        )

    output = StringIO()
    Console(file=output, width=100).print(rendered[0])
    visible = output.getvalue()
    assert "record-4" in visible
    assert "record-5" not in visible
    assert "ctrl+o" in visible.lower()


@pytest.mark.parametrize("budget, expected_hidden", [(1, 6), (1000, 1)])
def test_shell_reports_one_count_for_both_limits(bound_ui_settings, monkeypatch, budget, expected_hidden):
    """Combine omitted shell lines with character clipping in one expansion count"""
    bound_ui_settings.set_value(key="limits.compact_preview_chars", value=budget)
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    content = "\n".join(f"record-{index}" for index in range(6))

    with use_cli_projection(projection=CliAgentProjection()):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "produce-output"}),
            result=ToolResult(name="shell", status="ok", output=content),
        )

    output = StringIO()
    Console(file=output, width=100).print(rendered[0])
    hints = [line.strip() for line in output.getvalue().splitlines() if "ctrl+o" in line.lower()]
    assert hints == [i18n.t(key="compact.more_lines", n=expected_hidden)]


def test_configured_character_budget_applies_to_shell(bound_ui_settings, monkeypatch):
    """Read the character budget from the inherited appearance configuration"""
    bound_ui_settings.set_value(key="limits.compact_preview_chars", value=40)
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.show_tool_combined(
            call=ToolCall(command="", tool_name="shell", args={"command": "produce-output"}),
            result=ToolResult(name="shell", status="ok", output="x" * 80),
        )

    output = StringIO()
    Console(file=output, width=100).print(rendered[0])
    assert 0 < output.getvalue().count("x") <= 40
    assert "ctrl+o" in output.getvalue().lower()
