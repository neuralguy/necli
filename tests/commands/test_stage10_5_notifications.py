from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.interfaces.cli.commands.menus.notifications import toggle_notifications


@pytest.mark.parametrize("enabled", [True, False])
def test_notifications_toggle_and_preview(enabled):
    """Persist the opposite preference and preview only enabled notifications"""
    values = {"notifications_enabled": enabled}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    settings.set_value = lambda *, key, value: values.update({key: value})
    notifications = Mock()
    services = SimpleNamespace(settings=settings)
    toggle_notifications(services=services, notifications=notifications)
    assert values["notifications_enabled"] is not enabled

    if enabled:
        notifications.notify_test.assert_not_called()
    else:
        notifications.notify_test.assert_called_once_with()
