from types import SimpleNamespace

from necli.interfaces.cli.commands import activity_display
from necli.interfaces.cli.commands.activity_display import _notify_turn_done
from necli.interfaces.cli.ui import notifications as notification_module
from necli.interfaces.cli.ui.notifications import DesktopNotifications


class FakeLocalization:
    """Return deterministic localized message content"""

    def t(self, *, key, **kwargs):
        """Format a localized message for assertions"""
        return f"{key}:{kwargs.get('time', '')}"

    def format_duration(self, *, seconds):
        """Format a duration deterministically"""
        return f"{seconds}s"


def test_duplicate_suppression_is_independent_per_owner(monkeypatch):
    """Check notifications maintain duplicate gates independently"""
    sent = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.notifications._send_in_thread",
        lambda **kwargs: sent.append(kwargs),
    )
    settings = SimpleNamespace(get=lambda **kwargs: True)
    background = SimpleNamespace(running=lambda: False)
    diagnostics = SimpleNamespace()
    first = DesktopNotifications(
        settings=settings,
        localization=FakeLocalization(),
        background=background,
        diagnostics=diagnostics,
    )
    second = DesktopNotifications(
        settings=settings,
        localization=FakeLocalization(),
        background=background,
        diagnostics=diagnostics,
    )

    assert first.notify_turn_finished(elapsed=60, focused=False, now=10)
    assert not first.notify_turn_finished(elapsed=60, focused=False, now=12)
    assert second.notify_turn_finished(elapsed=60, focused=False, now=10)
    assert len(sent) == 2


def test_cancelled_turn_does_not_notify_or_delay_next_completion(monkeypatch):
    """Exercise cancellation and normal completion through the terminal notification path"""
    sent = []
    monkeypatch.setattr(
        target=notification_module, name="_send_in_thread",
        value=lambda **kwargs: sent.append(kwargs),
    )
    monkeypatch.setattr(
        target=activity_display.time, name="monotonic", value=lambda: 10.0,
    )
    notifications = DesktopNotifications(
        settings=SimpleNamespace(get=lambda **kwargs: True),
        localization=FakeLocalization(),
        background=SimpleNamespace(running=lambda: False),
        diagnostics=SimpleNamespace(),
    )
    state = SimpleNamespace(
        shell=SimpleNamespace(focused=False),
        agent_run=SimpleNamespace(context=SimpleNamespace(
            waiting_for_background=False,
            has_running_subagents=lambda: False,
        )),
        notifications=notifications,
    )
    _notify_turn_done(elapsed=80.0, state=state, cancelled=True)
    assert sent == []
    assert notifications.last_notify_monotonic == 0.0
    _notify_turn_done(elapsed=80.0, state=state)
    assert len(sent) == 1


def test_background_work_suppresses_notifications(monkeypatch):
    """Check background work blocks the notification path"""
    sent = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.notifications._send_in_thread",
        lambda **kwargs: sent.append(kwargs),
    )
    notifications = DesktopNotifications(
        settings=SimpleNamespace(get=lambda **kwargs: True),
        localization=FakeLocalization(),
        background=SimpleNamespace(running=lambda: True),
        diagnostics=SimpleNamespace(),
    )

    assert not notifications.notify_turn_finished(elapsed=60, focused=False, now=10)
    assert sent == []
