import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.telegram.permissions import TelegramPermissionBroker


async def test_permission_brokers_isolate_decisions_and_report_unavailable() -> None:
    """Keep approval decisions independent and deny unavailable approvals"""
    request = PermissionRequest(risk=RiskAssessment(level="low"), operation="read")
    allowed = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=AsyncMock(return_value=True))
    )
    denied = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=AsyncMock(return_value=False))
    )
    unavailable = TelegramPermissionBroker(bridge=SimpleNamespace(is_running=False))
    timed_out = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=AsyncMock(return_value=None))
    )

    decisions = await asyncio.gather(allowed.decide(request=request), denied.decide(request=request))
    assert decisions[0].allowed is True
    assert decisions[1].allowed is False

    for broker in (unavailable, timed_out):
        decision = await broker.decide(request=request)
        assert decision.allowed is False
        assert decision.reason == "Telegram approval is unavailable"
