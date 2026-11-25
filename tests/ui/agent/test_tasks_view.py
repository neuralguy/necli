from io import StringIO

import pytest
from rich.console import Console

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize("expanded", [False, True])
def test_tasks_render_readable_rows(monkeypatch, expanded):
    """Exercise terminal rendering without exposing the model-facing JSON"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    result = ToolResult(name="tasks", status="ok", output='{"shell_jobs": []}', data={
        "shell_jobs": [{"id": "bg-1", "status": "running", "elapsed_seconds": 2, "command": "sleep 10", "cwd": "/project", "exit_code": 0, "cancel_requested": False, "output": "output-marker"}],
        "subagent_runs": [{"id": "run-1", "name": "Fix bug", "status": "running", "elapsed_seconds": 3, "phases": [{"name": "Research", "status": "running", "workers": [1]}], "workers": [{"index": 1, "label": "Inspect", "role": "scout", "model_label": "model", "status": "running", "depends_on": [], "iteration": 1, "cancel_requested": False, "prompt": "prompt-marker", "calls": [], "output": "worker-marker"}]}],
    })
    projection = CliAgentProjection()

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        tool_view.show_tool_combined(call=ToolCall(command="tasks", tool_name="tasks", args={}), result=result)

    output = StringIO()
    Console(file=output, width=100).print(rendered[0])
    text = output.getvalue()
    assert "bg-1" in text
    assert "sleep 10" in text
    assert "Fix bug" in text
    assert "Research" in text
    assert "Inspect" in text
    assert "shell_jobs" not in text
    assert ("output-marker" in text) == expanded
    assert ("prompt-marker" in text) == expanded
    assert projection.render_store.items[0].payload["result"]["output"] == result.output


def test_tasks_empty_render(monkeypatch):
    """Show an informative empty state instead of an opening JSON brace"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))

    with use_cli_projection(projection=CliAgentProjection()):
        tool_view.show_tool_combined(call=ToolCall(command="tasks", tool_name="tasks", args={}), result=ToolResult(name="tasks", status="ok", output="{}", data={"shell_jobs": [], "subagent_runs": []}))

    output = StringIO()
    Console(file=output, width=80).print(rendered[0])
    assert "{" not in output.getvalue()
