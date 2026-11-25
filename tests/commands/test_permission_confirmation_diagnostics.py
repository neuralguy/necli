from __future__ import annotations

import pytest

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands import permission_prompt


class Sink:
    def __init__(self):
        self.events = []

    def record(self, **event):
        self.events.append(event)


@pytest.mark.asyncio
async def test_async_confirmation_denies_and_records_only_its_session(monkeypatch):
    monkeypatch.setattr(permission_prompt, "_is_headless", lambda: False)

    async def failed(**_kwargs):
        raise OSError("overlay unavailable")

    monkeypatch.setattr(permission_prompt, "_ask_menu", failed)
    first_sink, second_sink = Sink(), Sink()
    first = permission_prompt.TerminalPermissionConfirmation(
        permissions=object(), diagnostics=first_sink
    )
    second = permission_prompt.TerminalPermissionConfirmation(
        permissions=object(), diagnostics=second_sink
    )
    request = PermissionRequest(operation="shell", risk=RiskAssessment(level="high"))
    result = await first.decide(request=request)
    assert result.allowed is False
    assert "failed" in result.reason.lower()
    assert second_sink.events == []
    assert len(first_sink.events) == 1
    event = first_sink.events[0]
    assert event["event_name"] == "cli.permission.confirmation_failed"
    assert event["values"]["error_type"] == "OSError"
    assert "overlay unavailable" in event["values"]["traceback"]

    other_result = await second.decide(request=request)
    assert other_result.allowed is False
    assert len(second_sink.events) == 1
    assert len(first_sink.events) == 1


def test_sync_confirmation_denies_on_menu_failure_and_uses_sink(monkeypatch):
    monkeypatch.setattr(permission_prompt, "_is_headless", lambda: False)

    def failing_ui(*, coro, shell):
        coro.close()
        raise RuntimeError("UI failed")

    monkeypatch.setattr(permission_prompt, "run_ui_sync", failing_ui)
    sink = Sink()
    request = PermissionRequest(operation="shell", risk=RiskAssessment(level="high"))
    assert (
        permission_prompt.confirm_tool_call_sync(request, permissions=object(), diagnostics=sink)
        is False
    )
    assert sink.events[0]["event_name"] == "cli.permission.menu_failed"
    assert sink.events[0]["values"]["error_type"] == "RuntimeError"

