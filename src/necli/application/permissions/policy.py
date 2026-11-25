from necli.core.models.permission import PermissionDecision


class AllowAllPermissionPolicy:
    """Allow tool requests for an explicitly trusted execution"""

    async def decide(self, *, request):
        """Grant the tool request through the permission policy interface"""
        return PermissionDecision(allowed=True)


class ConfiguredPermissionPolicy:
    """Apply configured allow and deny rules before confirmation"""

    def __init__(self, *, decision_lookup, confirmation_policy):
        """Store decision lookup and confirmation policy"""
        self.decision_lookup = decision_lookup
        self.confirmation_policy = confirmation_policy

    async def decide(self, *, request):
        """Resolve configured decisions and delegate confirmation"""
        decision = self.decision_lookup(tool=request.operation)

        if decision == "deny":
            return PermissionDecision(allowed=False, reason=f"Tool '{request.operation}' is blocked by permission settings (deny). Manage via: /permissions")

        if decision == "allow":
            return PermissionDecision(allowed=True)

        return await self.confirmation_policy.decide(request=request)
