from types import SimpleNamespace

import pytest

from necli.application.agent.subagents.control import SubagentControl
from necli.interfaces.cli.ui.agent.subagent_view import SubagentBuffer, SwarmOverlay


@pytest.mark.parametrize("focus", ["agents", "phases"])
def test_swarm_cancellation_requires_agent_focus(focus, monkeypatch, bound_ui_settings) -> None:
    """Cancel the selected agent only while the agent list has focus"""
    controls = [
        SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None)),
        SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None)),
    ]
    buffers = [
        SubagentBuffer(index=0, prompt="first", control=controls[0]),
        SubagentBuffer(index=1, prompt="second", control=controls[1]),
    ]
    tracker = SimpleNamespace(phase_names=lambda: [], active_phase=lambda: None, running=True)
    overlay = SwarmOverlay(tracker=tracker)
    overlay._visible = lambda: buffers
    overlay._sel = 1
    overlay._focus = focus
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.subagent_view.tr", lambda *, key: key,
    )

    assert overlay.handle_key(key="c-x", event=None) is True
    assert controls[0].cancel_requested is False

    if focus == "agents":
        assert controls[1].cancel_requested is True
        assert "subagent.cancel_hint" in overlay.hint()
    else:
        assert controls[1].cancel_requested is False
        assert "subagent.cancel_hint" not in overlay.hint()


def test_restored_buffer_accepts_runtime_control() -> None:
    """Check a buffer delegates cancellation to its injected runtime control"""
    control = SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None))
    buffer = SubagentBuffer(index=0, prompt="task", control=control)
    buffer.status = "running"

    assert buffer.request_cancel() is True
    assert control.cancel_requested is True
    assert buffer.status == "stopping"
