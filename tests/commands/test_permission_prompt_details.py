from unittest.mock import Mock

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands.permission_prompt import PermissionOverlay


def destructive_overlay():
    """Build a destructive permission chooser with observable completion"""
    request = PermissionRequest(
        operation="shell",
        resources=("/target",),
        risk=RiskAssessment(level="destructive", facts=("irreversible",)),
    )
    overlay = PermissionOverlay(request=request, emoji="!", label=request.operation, color_role="error")
    overlay.finish = Mock()
    return overlay


def test_destructive_prompt_defaults_to_deny_on_enter():
    """A destructive request is denied if the default is submitted"""
    overlay = destructive_overlay()
    assert overlay.selected == 4
    assert overlay.options[overlay.selected]["reach"] == 0
    overlay.handle_key(key="enter", event=None)
    overlay.finish.assert_called_once_with(4)


def test_digit_selects_without_submitting_until_enter():
    """Selecting an allow choice by number requires a separate confirmation"""
    overlay = destructive_overlay()
    overlay.handle_key(key="1", event=None)
    assert overlay.selected == 0
    overlay.finish.assert_not_called()
    overlay.handle_key(key="enter", event=None)
    overlay.finish.assert_called_once_with(0)


def test_escape_cancels_after_selecting_allow():
    """Cancelling an allow selection does not submit permission"""
    overlay = destructive_overlay()
    overlay.handle_key(key="1", event=None)
    overlay.handle_key(key="escape", event=None)
    overlay.finish.assert_called_once_with(None)


def test_destructive_prompt_renders_operation_and_preview(bound_ui_settings):
    """Show the operation, resource, and risk fact in the real preview"""
    overlay = destructive_overlay()
    rendered = overlay.render(width=80)
    assert "shell" in rendered
    assert "/target" in rendered
    assert "irreversible" in rendered

