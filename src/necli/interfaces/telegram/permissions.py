from __future__ import annotations

from typing import TYPE_CHECKING

from necli.core.models.permission import PermissionDecision, PermissionRequest
from necli.interfaces.telegram.view_helpers import escape_html

if TYPE_CHECKING:
    from necli.interfaces.telegram.bridge import TelegramBridge


class TelegramPermissionBroker:
    """Resolve permission requests through Telegram approval"""

    def __init__(self, *, bridge: TelegramBridge) -> None:
        """Bind the bridge owned by composition"""
        self._bridge = bridge

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        """Await approval without blocking the bridge event loop"""

        if not self._bridge.is_running:
            return PermissionDecision(allowed=False, reason="Telegram approval is unavailable")

        resources = ", ".join(request.resources)
        description = self._bridge.localization.t(
            key="tgm.permission_request", operation=request.operation, resources=resources, risk=request.risk.level,
        )

        if request.risk.facts:
            description += "\n" + "\n".join(request.risk.facts)
        answer = await self._bridge.request_approval(text=escape_html(value=description))

        if answer is None:
            return PermissionDecision(allowed=False, reason="Telegram approval is unavailable")

        return PermissionDecision(allowed=answer, reason="telegram approval")
