import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.telegram.permissions import TelegramPermissionBroker


def test_permission_brokers_isolate_decisions_and_report_unavailable() -> None:
    """Check isolated approval outcomes and unavailable transport errors"""
    request = PermissionRequest(risk=RiskAssessment(level="low"), operation="read")
    allowed = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=lambda **kwargs: True)
    )
    denied = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=lambda **kwargs: False)
    )
    unavailable = TelegramPermissionBroker(bridge=SimpleNamespace(is_running=False))
    timed_out = TelegramPermissionBroker(
        bridge=SimpleNamespace(is_running=True, request_approval=lambda **kwargs: None)
    )

    async def verify() -> None:
        """Exercise independent decisions on the live asynchronous path"""
        decisions = await asyncio.gather(
            allowed.decide(request=request), denied.decide(request=request)
        )
        assert decisions[0].allowed is True
        assert decisions[1].allowed is False

        with pytest.raises(RuntimeError, match="unavailable"):
            await unavailable.decide(request=request)

        with pytest.raises(RuntimeError, match="unavailable"):
            await timed_out.decide(request=request)

    asyncio.run(main=verify())
