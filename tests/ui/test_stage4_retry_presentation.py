from types import SimpleNamespace

from necli.core.models.streaming import ModelRetryAttempted, ModelRetryScheduled
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter


def test_retry_reaction_and_display(monkeypatch):
    """React once to scheduling and preserve the existing retry display event"""
    reactions = []
    display = []
    streamed = []
    hooks = SimpleNamespace(notify_retry=lambda: reactions.append("retry"))
    presenter = RichAgentPresenter(
        projection=SimpleNamespace(
            emit=lambda *, event: display.append(event),
            stream=SimpleNamespace(emit=lambda *, event: streamed.append(event)),
        ),
        shell=None,
        ui=SimpleNamespace(),
        processes=None,
        mascot_hooks=hooks,
    )
    scheduled = ModelRetryScheduled(attempt=1, total=6, error="transient", delay=2)
    attempted = ModelRetryAttempted(attempt=1, total=6, error="transient")
    presenter.emit(event=scheduled)
    presenter.emit(event=attempted)
    assert streamed == [scheduled, attempted]
    assert reactions == ["retry"]
    assert len(display) == 1
    assert display[0].kind == "retry"
    assert display[0].error == "transient"
    assert display[0].attempt == 1
    assert display[0].total == 6
