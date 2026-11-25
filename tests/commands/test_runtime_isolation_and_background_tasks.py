from __future__ import annotations

from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.activity_display import _mirror_user_to_tg, _notify_turn_done
from necli.interfaces.cli.ui.agent import background_view
from necli.interfaces.cli.ui.agent.background_view import BackgroundTaskView


@pytest.mark.parametrize("running", [True, False])
def test_telegram_mirroring_uses_each_states_bridge(running):
    messages_a, messages_b = [], []

    def state(messages):
        bridge = SimpleNamespace(
            is_running=True, send=lambda *args, **kwargs: messages.append((args, kwargs))
        )
        return SimpleNamespace(telegram_bridge=bridge)

    a, b = state(messages_a), state(messages_b)
    if running:
        _mirror_user_to_tg(text="<tag>", tg_bridge=a.telegram_bridge, state=a)
        _mirror_user_to_tg(text="B", tg_bridge=b.telegram_bridge, state=b)
        assert messages_a[0][1]["text"].endswith("&lt;tag&gt;")
        assert messages_b[0][1]["text"].endswith("B")
    else:
        a.telegram_bridge.is_running = False
        _mirror_user_to_tg(text="secret", tg_bridge=a.telegram_bridge, state=a)
        assert not messages_a and not messages_b


def test_background_cancellation_targets_correct_owned_manager():
    calls_a, calls_b = [], []
    job = SimpleNamespace(id="same-job-id", status="running")
    a = BackgroundTaskView(job=job, cancel_job=lambda **kw: calls_a.append(kw) or True)
    b = BackgroundTaskView(job=job, cancel_job=lambda **kw: calls_b.append(kw) or True)
    assert a.cancel() is True
    assert calls_a == [{"job_id": "same-job-id"}]
    assert calls_b == []
    assert b.cancel() is True
    assert calls_b == [{"job_id": "same-job-id"}]


@pytest.mark.parametrize(
    ("status", "deliver_result", "expected_blocks"),
    [("cancelled", False, 1), ("done", True, 1), ("done", False, 0), ("running", False, 0)],
)
def test_background_final_block_visibility(monkeypatch, status, deliver_result, expected_blocks):
    """Keep cancelled commands visible without enabling result delivery"""
    detached = []
    blocks = []
    job = SimpleNamespace(
        id="bg-cancel", status=status, deliver_result=deliver_result,
        output="partial output", exit_code=130, command="sleep 30",
        started_at=1.0, finished_at=2.0,
    )
    view = BackgroundTaskView(job=job)
    view.shell = SimpleNamespace(detach_rows=lambda **kwargs: detached.append(kwargs))
    monkeypatch.setattr(
        target=background_view, name="show_tool_combined",
        value=lambda **kwargs: blocks.append(kwargs),
    )

    view.detach()

    assert detached == [{"key": "background-bg-cancel"}]
    assert len(blocks) == expected_blocks
    assert job.deliver_result is deliver_result

    if blocks:
        assert blocks[0]["result"].output == "partial output"
        assert blocks[0]["call"].args == {"command": "sleep 30", "background": True}

    if status == "cancelled":
        assert blocks[0]["result"].status == "error"
        assert blocks[0]["result"].exit_code == 130


def test_unbound_background_cancel_is_safe():
    job = SimpleNamespace(
        id="job-42", status="running", revision=0, output="output", command="echo hi"
    )
    view = BackgroundTaskView(job=job)
    assert view.cancel() is False


def test_desktop_notifications_do_not_cross_terminal_runs():
    calls_a, calls_b = [], []

    def state(calls):
        return SimpleNamespace(
            shell=SimpleNamespace(focused=False),
            agent_run=SimpleNamespace(context=SimpleNamespace(
                waiting_for_background=False, has_running_subagents=lambda: False,
            )),
            notifications=SimpleNamespace(
                notify_turn_finished=lambda **kwargs: calls.append(kwargs)
            ),
        )

    a, b = state(calls_a), state(calls_b)
    _notify_turn_done(elapsed=80.0, state=a)
    assert len(calls_a) == 1 and not calls_b
    _notify_turn_done(elapsed=55.0, state=b, cancelled=True)
    assert len(calls_b) == 1 and calls_b[0]["cancelled"] is True
