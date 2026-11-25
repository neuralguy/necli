from types import SimpleNamespace

from necli.application.agent.subagents.activity import SubagentActivity
from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
)
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import SubagentRenderer
from necli.interfaces.telegram.projection import TelegramProjection


def test_waiting_remains_active_and_resumes_without_resetting_time(bound_ui_settings, monkeypatch):
    """Project waiting and resumption through session state and both user interfaces"""
    monkeypatch.setattr(target="necli.interfaces.cli.ui.agent.subagent_view.get_shell", name=lambda: None)
    control = SimpleNamespace(cancel_requested=False, in_tool_thread=False)
    task = SubagentTask(prompt="fix", role="implement")
    start = SubagentRunStarted(run_id="checks", tasks=(task,), model_labels=("model",), controls=(control,))
    activity = SubagentActivity()
    cli = CliAgentProjection()
    telegram = TelegramProjection()

    for projection in (activity, cli, telegram):
        projection.emit(event=start)
        projection.emit(event=SubagentProgressEvent(run_id="checks", index=0, kind="started"))
        projection.emit(event=SubagentProgressEvent(run_id="checks", index=0, kind="waiting"))

    buffer = cli.subagents["checks"][1][0]
    started = buffer.activity_start_time
    assert buffer.status == "waiting"
    assert SubagentRenderer(buffer=buffer).status_glyph()[0] == "◷"
    assert telegram.subagent_runs["checks"].buffers[0].status == "waiting"
    assert activity.snapshots()[0]["phases"][0]["status"] == "running"

    for projection in (activity, cli, telegram):
        projection.emit(event=SubagentProgressEvent(run_id="checks", index=0, kind="resumed"))

    assert buffer.activity_start_time == started
    assert buffer.status == "starting"

    for projection in (activity, cli, telegram):
        projection.emit(event=SubagentRunFinished(run_id="checks", results=(SubagentResult(task_index=0, response="done"),)))

    assert buffer.status == "done"


def test_waiting_buffer_can_cancel():
    """Allow cancellation while a worker is waiting"""
    requested = []
    control = SimpleNamespace(request_cancel=lambda: requested.append(True) or True)
    buffer = SubagentBuffer(index=0, prompt="fix", control=control)
    buffer.on_waiting()
    assert buffer.request_cancel() is True
    assert requested == [True]
    assert buffer.status == "stopping"
