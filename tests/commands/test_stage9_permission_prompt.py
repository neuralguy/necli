from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands.permission_prompt import PermissionOverlay


def test_permission_displays_unknown_operation_without_metadata(bound_ui_settings):
    """Render unknown operations from neutral request facts and display metadata"""
    request = PermissionRequest(operation="unregistered.operation", resources=("resource-a",), risk=RiskAssessment(level="high", facts=("irreversible",)))
    overlay = PermissionOverlay(request=request, emoji="!", label=request.operation, color_role="error")
    rendered = overlay.render(width=80)
    assert "unregistered.operation" in rendered
    assert "resource-a" in rendered
    assert "irreversible" in rendered
