import asyncio
from types import SimpleNamespace

from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands.permission_policy import ConfigPermissionPolicy


def test_allow_decision_skips_confirmation(monkeypatch) -> None:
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


def test_ask_decision_runs_confirmation_and_preserves_outcome(monkeypatch) -> None:
    outcomes = iter((True, False))
    calls = []

    def confirm(request):
        calls.append(request)
        return next(outcomes)

    permissions = SimpleNamespace(get_decision=lambda *, tool: "ask")

    class Confirmation:
        async def decide(self, *, request):
            allowed = confirm(request)
            return PermissionDecision(
                allowed=allowed,
                reason=""
                if allowed
                else "User denied execution of 'shell'. Take this into account and suggest an alternative",
            )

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

    assert allowed.allowed is True
    assert denied.allowed is False
    assert (
        denied.reason
        == "User denied execution of 'shell'. Take this into account and suggest an alternative"
    )
    assert calls == [request, request]
