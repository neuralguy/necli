from typing import Protocol

from necli.core.models.permission import PermissionDecision, PermissionRequest


class PermissionPolicy(Protocol):
    """Defines asynchronous permission decisions"""

    async def decide(self, request: PermissionRequest) -> PermissionDecision:
        """Evaluates a permission request"""
