from io import StringIO

import pytest
from rich.console import Console, Group
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import replay, tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.renderer_primitives import limit_tool_output

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("length", [999, 1000, 1001])
@pytest.mark.parametrize("width", [40, 120])
def test_character_boundary_ignores_ansi_and_wrapped_newlines(length, width):
    """Count Unicode text without ANSI styles or terminal wrapping"""
    source = "я" * length
    rows = [Text.from_ansi(text=f"\x1b[31m{source}\x1b[0m")]
    output = StringIO()
    console = Console(file=output, width=width)
    limited = limit_tool_output(rows=rows, max_chars=1000, hint="OUTPUT_SHORTENED", console=console)
    console.print(Group(*limited))
    actual = output.getvalue().replace("\n", "")

    if length > 1000:
        assert actual == f"{source[:1000]}OUTPUT_SHORTENED"
    else:
        assert limited is rows
        assert actual == source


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
