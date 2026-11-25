from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.activity_display import _mirror_user_to_tg, _notify_turn_done
from necli.interfaces.cli.commands.menus.telegram import telegram_interactive
from necli.interfaces.cli.ui.agent.background_view import (
    BackgroundTaskOverlay,
    BackgroundTaskView,
    _status,
)
from necli.interfaces.cli.ui.agent.subagent_renderer import SubagentRenderer


@pytest.mark.parametrize("name", ["status", "new_chat"])
def test_telegram_bridge_not_shared_by_states(name):
    messages_a, messages_b = [], []

    def state(messages):
        bridge = SimpleNamespace(
            is_running=True, send=lambda *args, **kwargs: messages.append((args, kwargs))
        )
        return SimpleNamespace(telegram_bridge=bridge)

    a, b = state(messages_a), state(messages_b)
    # An unrecognized action is harmless, but no transport is looked up globally.
    assert a.telegram_bridge is not b.telegram_bridge
    if name == "status":
        _mirror_user_to_tg(text="<tag>", tg_bridge=a.telegram_bridge, state=a)
        _mirror_user_to_tg(text="B", tg_bridge=b.telegram_bridge, state=b)
        assert messages_a[0][1]["text"].endswith("&lt;tag&gt;")
        assert messages_b[0][1]["text"].endswith("B")
    else:
        a.telegram_bridge.is_running = False
        _mirror_user_to_tg(text="secret", tg_bridge=a.telegram_bridge, state=a)
        assert not messages_a and not messages_b



def test_telegram_toggle_no_transport_does_not_start_another_session(bound_ui_settings):
    events = []
    state = SimpleNamespace(
        telegram_bridge=None,
        frontend_services=SimpleNamespace(
            diagnostics=SimpleNamespace(record=lambda **kwargs: events.append(kwargs))
        ),
    )
    shell = SimpleNamespace(print_block=lambda **kwargs: events.append(kwargs))
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key), settings=bound_ui_settings)
    asyncio.run(telegram_interactive(bridge=None, settings=object(), shell=shell, ui=ui, diagnostics=state.frontend_services.diagnostics))
    assert str(events[0]["renderable"]) == "tg.pool_unavailable"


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


@pytest.mark.parametrize("timestamp", [0.0, 0.15, 1.2])
def test_running_task_glyphs_are_static(monkeypatch, timestamp, bound_ui_settings):
    """Check running command and subagent markers do not change with time"""
    monkeypatch.setattr(target=time, name="monotonic", value=lambda: timestamp)
    job = SimpleNamespace(status="running")

    assert _status(job=job)[0] == "◯"
    assert SubagentRenderer(buffer=job).status_glyph()[0] == "◯"


@pytest.mark.parametrize(
    ("status", "glyph"),
    [("done", "✓"), ("error", "✗"), ("timeout", "✗"), ("cancelled", "■")],
)
def test_background_terminal_status_glyphs(status, glyph, bound_ui_settings):
    """Check completed commands preserve their outcome markers"""
    assert _status(job=SimpleNamespace(status=status))[0] == glyph


def test_unbound_background_cancel_is_safe():
    job = SimpleNamespace(
        id="job-42", status="running", revision=0, output="output", command="echo hi"
    )
    view = BackgroundTaskView(job=job)
    assert view.cancel() is False
    overlay = BackgroundTaskOverlay(job=job, snapshot_output=None)
    assert overlay.snapshot_output is None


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
