from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from necli.core.models.permission import PermissionDecision, PermissionRequest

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
            raise RuntimeError("Telegram approval is unavailable")

        resources = ", ".join(request.resources)
        answer = await asyncio.to_thread(
            self._bridge.request_approval,
            text=f"Allow {request.operation} on {resources}? Risk: {request.risk.level}",
        )

        if answer is None:
            raise RuntimeError("Telegram approval is unavailable")

        return PermissionDecision(allowed=answer, reason="telegram approval")
