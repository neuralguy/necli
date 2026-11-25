from types import SimpleNamespace

from rich.console import Console

from necli.interfaces.cli.ui.agent.subagent_overlays import TasksOverlay
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import execution_lines
from necli.interfaces.cli.ui.agent.subagent_view import (
    _full_argument_lines,
    _scan_group_line,
    _wrap_preserve,
)


def test_archived_task_overlay_renders_execution_output_and_response(bound_ui_settings):
    """Render a pure execution buffer and its archived history"""
    buffer = SubagentBuffer(index=0, prompt="Task body", label="Build")
    buffer.on_start()
    buffer.on_tool_start(tool_name="shell", command="run", args={"command": "run"})
    buffer.on_tool_done(output="result")
    buffer.on_done(response="Completed response")

    def render_execution(*, buffer, width, full):
        """Render archived execution facts through shared helpers"""
        return execution_lines(
            buffer=buffer,
            width=width,
            full=full,
            wrap_text=_wrap_preserve,
            scan_group=_scan_group_line,
            argument_lines=_full_argument_lines,
        )

    overlay = TasksOverlay(
        session=SimpleNamespace(subagent_runs=[{"name": "Run", "buffers": [buffer.to_dict()]}]),
        render_execution=render_execution,
    )
    console = Console(width=80)

    with console.capture() as captured:
        console.print(overlay.render(width=80))

    assert "Completed response" in captured.get()
    assert any("result" in line.plain for line in render_execution(buffer=buffer, width=80, full=True))
