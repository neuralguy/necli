from types import SimpleNamespace

from necli.core.models.agent_events import ToolFinished
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.commands.agent_presentation import create_run_presenter
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


class _Hooks:
    def __init__(self):
        self.results = []
        self.retries = 0

    def notify_tool_result(self, result):
        self.results.append(result)

    def notify_retry(self):
        self.retries += 1


def _state(hooks):
    projection = CliAgentProjection()
    ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key, default=None: default))
    background = object()
    return SimpleNamespace(
        projection=projection,
        shell=SimpleNamespace(ui=ui),
        frontend_services=SimpleNamespace(settings=ui.settings),
        agent_run=SimpleNamespace(runtime=SimpleNamespace(background=background)),
        mascot_hooks=hooks,
    )


def test_presenter_factory_injects_mascot_and_background_from_own_run():
    hooks = _Hooks()
    state = _state(hooks)
    presenter = create_run_presenter(state=state)
    assert presenter.mascot_hooks is hooks
    assert presenter.shell is state.shell
    assert presenter.processes is state.agent_run.runtime.background


def test_mascot_updates_cannot_cross_two_presenter_sessions(monkeypatch):
    rendered = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **kwargs: rendered.append(kwargs),
    )
    left, right = _state(_Hooks()), _state(_Hooks())
    left_presenter = create_run_presenter(state=left)
    right_presenter = create_run_presenter(state=right)
    left_result = ToolResult(name="read", status="error", output="left failed")
    right_result = ToolResult(name="read", status="ok", output="right succeeded")
    call = ToolCall(command="", tool_name="read", id="read-left", args={})

    left_presenter.emit(ToolFinished(call=call, result=left_result))
    assert left.mascot_hooks.results == [left_result]
    assert right.mascot_hooks.results == []
    right_presenter.emit(ToolFinished(call=call, result=right_result))
    assert left.mascot_hooks.results == [left_result]
    assert right.mascot_hooks.results == [right_result]
    assert len(rendered) == 2


def test_presenter_without_mascot_is_valid_in_noninteractive_replay(monkeypatch):
    rendered = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **kwargs: rendered.append(kwargs),
    )
    projection = CliAgentProjection()
    presenter = RichAgentPresenter(
        projection=projection,
        shell=None,
        ui=SimpleNamespace(settings=SimpleNamespace(get=lambda *, key, default=None: default)),
        processes=object(),
    )
    result = ToolResult(name="read", status="ok", output="replayed")
    presenter.emit(ToolFinished(call=ToolCall(command="", tool_name="read"), result=result))
    assert len(rendered) == 1
