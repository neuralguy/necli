import asyncio
from types import SimpleNamespace

from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands.permission_policy import ConfigPermissionPolicy


def test_allow_decision_skips_confirmation() -> None:
    permissions = SimpleNamespace(get_decision=lambda *, tool: "allow")
    confirmation = SimpleNamespace(
        decide=lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not confirm allow"))
    )
    request = PermissionRequest(risk=RiskAssessment(level="high"), operation="shell")

    decision = asyncio.run(
        ConfigPermissionPolicy(permissions=permissions, confirmation=confirmation).decide(
            request=request
        )
    )

    assert decision.allowed is True
    assert decision.reason == ""


def test_ask_decision_forwards_request_and_returns_confirmation_decisions() -> None:
    expected = (PermissionDecision(allowed=True), PermissionDecision(allowed=False, reason="denied"))
    outcomes = iter(expected)
    calls = []

    def confirm(request):
        calls.append(request)
        return next(outcomes)

    permissions = SimpleNamespace(get_decision=lambda *, tool: "ask")

    class Confirmation:
        async def decide(self, *, request):
            return confirm(request)

    confirmation = Confirmation()
    request = PermissionRequest(
        risk=RiskAssessment(level="high", facts=("$ echo test",)),
        operation="shell",
        resources=("target.txt",),
        parameters={"command": "echo test"},
    )

    allowed = asyncio.run(
        ConfigPermissionPolicy(permissions=permissions, confirmation=confirmation).decide(
            request=request
        )
    )
    denied = asyncio.run(
        ConfigPermissionPolicy(permissions=permissions, confirmation=confirmation).decide(
            request=request
        )
    )

    assert allowed is expected[0]
    assert denied is expected[1]
    assert calls == [request, request]
