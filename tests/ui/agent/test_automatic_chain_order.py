from types import SimpleNamespace

from rich.console import Console
from io import StringIO

from necli.core.models.agent_events import SubagentProgressEvent, SubagentRunStarted, SubagentWorkerRegistered
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolCall
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import SubagentRenderer
from necli.interfaces.cli.ui.agent.subagent_view import AgentOverlay
from tests.ui.test_shell_dynamic_layout import ActivityShell


def test_automatic_chain_rows_follow_task_order(bound_ui_settings, monkeypatch):
    """Keep task identities stable while inserting automatic stages around each implementation"""
    shell = ActivityShell(count=0, kind="agent")
    shell.print_block = lambda *, renderable: console.print(renderable)
    monkeypatch.setattr(target="necli.interfaces.cli.ui.agent.subagent_view.get_shell", name=lambda: shell)
    control = SimpleNamespace(cancel_requested=False, in_tool_thread=False)
    projection = CliAgentProjection()
    projection.emit(event=SubagentRunStarted(
        run_id="ordered", tasks=(SubagentTask(prompt="first", role="implement"), SubagentTask(prompt="second", role="implement")),
        model_labels=("model", "model"), controls=(control, control),
    ))
    shell._row_focus = 0

    for index, role, parent in ((2, "scout", 0), (3, "scout", 1), (4, "verify", 0), (5, "verify", 1)):
        projection.emit(event=SubagentWorkerRegistered(
            run_id="ordered", index=index, role=role, parent_index=parent, label=f"{role}-{parent}",
            phase="", model_label="model", prompt="task", control=control,
        ))

    tracker, buffers, _ = projection.subagents["ordered"]
    assert [buffer.index for buffer in buffers] == list(range(6))
    assert [buffer.index for buffer in tracker.phase_buffers(phase="Agents")] == [2, 0, 4, 3, 1, 5]
    assert [int(key.rsplit("-", 1)[1]) for key in shell._rows_order] == [2, 0, 4, 3, 1, 5]
    assert shell._row_focus == 1
    projection.emit(event=SubagentProgressEvent(run_id="ordered", index=0, kind="waiting"))
    projection.emit(event=SubagentProgressEvent(run_id="ordered", index=4, kind="started"))
    assert SubagentRenderer(buffer=buffers[0]).state_label() != SubagentRenderer(buffer=buffers[4]).state_label()
    assert SubagentRenderer(buffer=buffers[0]).state_label() in tracker.agent_row_label(buffer=buffers[0])
    assert SubagentRenderer(buffer=buffers[4]).state_label() in SubagentRenderer(buffer=buffers[4]).render_agent_row(width=100).plain
    for _ in range(135):
        projection.emit(event=SubagentProgressEvent(
            run_id="ordered", index=2, kind="tool_started",
            call=ToolCall(command="file.py", tool_name="read", args={"path": "file.py"}),
        ))

    assert buffers[2].tool_calls == 135
    assert len(buffers[2].tool_events) == 120
    assert "135" in tracker.agent_row_label(buffer=buffers[2])
    assert "135" in SubagentRenderer(buffer=buffers[2]).render_agent_row(width=160).plain
    saved = SubagentBuffer.from_dict(data=buffers[2].to_dict())
    assert saved.parent_index == 0
    assert saved.tool_calls == 135
    overlay_console = Console(width=160, color_system=None)

    with overlay_console.capture() as captured:
        overlay_console.print(AgentOverlay(tracker=tracker, buffer=saved).render(width=160))

    assert "135" in captured.get()
    output = StringIO()
    console = Console(file=output, width=120, color_system=None)
    console.print(tracker.render_view(width=120))
    assert output.getvalue().index("scout-0") < output.getvalue().index("verify-0")
    tracker.stop()


def test_insert_stage_keeps_mentor_focus(bound_ui_settings):
    """Keep the mentor selected when an automatic stage is inserted before an existing row"""
    shell = ActivityShell(count=1, kind="agent")
    shell._mentor_row = shell._rows["0"]
    shell._row_focus = 1
    shell.attach_rows(key="scout", group=shell._rows["0"], before_key="0")
    assert shell._row_focus == 2
    assert shell._rows_order == ["scout", "0"]
