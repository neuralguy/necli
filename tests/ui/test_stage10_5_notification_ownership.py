from types import SimpleNamespace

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
    assert [call["body"] for call in sent] == [
        "notifications.done_body:60s",
        "notifications.done_body:60s",
    ]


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
