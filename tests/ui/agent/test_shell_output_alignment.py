import pytest

from necli.core.models.tools import ToolResult
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("count", [2, 12])
@pytest.mark.parametrize("status", ["ok", "error"])
def test_shell_output_gutter_alignment(bound_ui_settings, expanded, count, status):
    """Align numbered shell output in compact, expanded and failed command previews"""
    projection = CliAgentProjection()
    output = "\n".join(f"content-{number}" for number in range(1, count + 1))

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        rows = tool_view._compact_preview_content(
            tool_name="shell", args={"command": "command"},
            result=ToolResult(name="shell", status=status, output=output),
        )

    content_rows = [row.plain for row in rows if "content-" in row.plain]
    columns = [row.index("content-") for row in content_rows]
    assert len(set(columns)) == 1
    assert columns[0] == 5 + len(str(count))

    if status == "ok" or expanded or count == 2:
        assert content_rows[0].startswith("  ⎿ ")
