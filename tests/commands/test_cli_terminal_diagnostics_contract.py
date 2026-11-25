import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands.activity_display import (
    _log_task_error,
    _mirror_user_to_tg,
    _notify_turn_done,
    _set_activity_status,
)
from necli.interfaces.cli.commands.command_dispatch import _apply_tg_action
from necli.interfaces.cli.commands.maintenance_tasks import _maybe_launch_recap


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, *, level, event_name, message, values):
        self.events.append((level, event_name, message, dict(values)))


def session(*, diagnostics=None, **attributes):
    diagnostics = diagnostics or Diagnostics()
    return SimpleNamespace(
        frontend_services=SimpleNamespace(diagnostics=diagnostics),
        shell=None,
        telegram_bridge=None,
        **attributes,
    )


def test_telegram_mirror_failure_is_logged_only_to_its_session():
    first, second = session(), session()
    broken_bridge = SimpleNamespace(
        is_running=True, send=lambda **kw: (_ for _ in ()).throw(OSError("disconnect"))
    )
    _mirror_user_to_tg("hello", broken_bridge, state=first)
    assert len(first.frontend_services.diagnostics.events) == 1
    level, name, _, values = first.frontend_services.diagnostics.events[0]
    assert (level, name) == ("error", "terminal.telegram_mirror_failed")
    assert values["error_type"] == "OSError"
    assert "OSError: disconnect" in values["traceback"]
    assert second.frontend_services.diagnostics.events == []


def test_failed_notification_is_logged_only_to_its_session():
    first, second = (
        session(
            notifications=SimpleNamespace(notify_turn_finished=lambda **kw: 1 / 0),
            agent_run=SimpleNamespace(context=SimpleNamespace(
                waiting_for_background=False, has_running_subagents=lambda: False,
            )),
        ),
        session(),
    )
    _notify_turn_done(elapsed=2.0, state=first)
    assert first.frontend_services.diagnostics.events[0][1] == "terminal.notification_failed"
    assert second.frontend_services.diagnostics.events == []


def test_unknown_telegram_action_is_logged_only_to_its_session():
    first, second = session(), session()
    asyncio.run(_apply_tg_action(state=first, action="unexpected"))
    assert first.frontend_services.diagnostics.events[0][1] == "terminal.telegram_unknown_action"
    assert first.frontend_services.diagnostics.events[0][3]["action"] == "unexpected"
    assert second.frontend_services.diagnostics.events == []


def test_failed_recap_source_is_logged_only_to_its_session():
    first, second = (
        session(msg_num=10, frontend_maintenance=SimpleNamespace(recap_source=lambda **kw: 1 / 0)),
        session(),
    )
    first.session = SimpleNamespace(id="a")
    _maybe_launch_recap(state=first)
    assert first.frontend_services.diagnostics.events[0][1] == "terminal.recap_source_failed"
    assert second.frontend_services.diagnostics.events == []


def test_task_done_callback_reports_to_the_bound_session_and_skips_cancelled():
    first, second = session(), session()

    async def run():
        async def failing():
            raise ValueError("failure")

        task = asyncio.create_task(failing(), name="test-detached")
        await asyncio.sleep(0)
        _log_task_error(task, state=first)
        cancelled = asyncio.create_task(asyncio.sleep(10))
        cancelled.cancel()
        try:
            await cancelled
        except asyncio.CancelledError:
            pass
        _log_task_error(cancelled, state=first)

    asyncio.run(run())
    assert [event[1] for event in first.frontend_services.diagnostics.events] == [
        "terminal.task_failed"
    ]
    assert first.frontend_services.diagnostics.events[0][3]["task_name"] == "test-detached"
    assert second.frontend_services.diagnostics.events == []


def test_terminal_activity_failure_is_logged_to_its_session(monkeypatch):
    from necli.interfaces.cli.commands import activity_display

    def bad_title(**kwargs):
        raise RuntimeError("terminal unavailable")

    monkeypatch.setattr(activity_display, "set_session_terminal_title", bad_title)
    first = session(prompt_input=None)
    first.session = SimpleNamespace(id="first")
    first.frontend_services.settings = SimpleNamespace(get=lambda **kw: "en")
    first.agent_run = SimpleNamespace(
        runtime=SimpleNamespace(diagnostics=first.frontend_services.diagnostics)
    )
    _set_activity_status(state=first, status="working")
    assert first.frontend_services.diagnostics.events[0][1] == "terminal.activity_failed"
