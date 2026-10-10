from necli.application.permissions.policy import ConfiguredPermissionPolicy
from necli.core.models.permission import PermissionDecision, PermissionRequest
from necli.core.ports.frontend_settings import PermissionSettings
from necli.core.ports.permission import PermissionPolicy


class ConfigPermissionPolicy:
    """Resolve configured decisions through narrow injected ports"""

    def __init__(self, *, permissions: PermissionSettings, confirmation: PermissionPolicy) -> None:
        """Bind permission settings and the selected confirmation policy"""
        self._policy = ConfiguredPermissionPolicy(
            decision_lookup=permissions.get_decision, confirmation_policy=confirmation
        )

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        """Resolve the configured decision for one operation"""
        return await self._policy.decide(request=request)
