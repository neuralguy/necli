from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.application.agent.subagents.control import SubagentControl
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import (
    RoundProgressEvent,
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunStarted,
)
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.telegram.permissions import TelegramPermissionBroker
from necli.interfaces.telegram.projection import TelegramProjection
from necli.interfaces.telegram.status import format_status
from necli.interfaces.telegram.subagent_views import _SubsView


def test_subagent_event_sequence_projects_and_renders_run_state() -> None:
    """Verify projected subagent lifecycle and the navigable run card"""
    controls = tuple(
        SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None))
        for _ in range(2)
    )
    projection = TelegramProjection()
    projection.emit(
        event=SubagentRunStarted(
            run_id="run",
            tasks=(
                SubagentTask(prompt="first <task>", role="worker", label="Alpha", phase="Plan"),
                SubagentTask(prompt="second", role="worker", label="Beta", phase="Build"),
            ),
            model_labels=("model-a", "model-b"),
            controls=controls,
            name="Release",
            phased=True,
        )
    )
    run = projection.subagent_runs["run"]

    assert projection.active_subagent_run is run
    assert [buffer.label for buffer in run.buffers] == ["Alpha", "Beta"]
    assert [buffer.phase for buffer in run.buffers] == ["Plan", "Build"]
    assert [buffer.control for buffer in run.buffers] == list(controls)

    projection.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="started"))
    projection.emit(
        event=SubagentProgressEvent(run_id="run", index=0, kind="chunk", text="complete ")
    )
    projection.emit(
        event=SubagentProgressEvent(run_id="run", index=0, kind="chunk", text="complete snapshot")
    )
    buffer = run.buffers[0]
    assert buffer.streaming_text == "complete snapshot"

    projection.emit(
        event=SubagentProgressEvent(run_id="run", index=0, kind="iteration", iteration=2)
    )
    projection.emit(
        event=SubagentProgressEvent(
            run_id="run",
            index=0,
            kind="usage",
            usage={"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 2},
        )
    )
    assert buffer.total_tokens == 15

    call = ToolCall(command="pytest -q", tool_name="shell")
    result = ToolResult(name="shell", status="ok", output="passed")
    projection.emit(
        event=SubagentProgressEvent(run_id="run", index=0, kind="tool_started", call=call)
    )
    projection.emit(
        event=SubagentProgressEvent(
            run_id="run", index=0, kind="tool_finished", call=call, result=result
        )
    )
    assert [event.status for event in buffer.tool_events] == ["done"]

    localization = SimpleNamespace(
        t=lambda *, key, **kwargs: key, format_duration=lambda seconds: str(seconds)
    )
    view = _SubsView(owner=SimpleNamespace(localization=localization), tracker=run)
    first = view._render()
    assert "first &lt;task&gt;" in first
    view._jump_phase(offset=1)
    assert view.agent_index == 1
    view._jump_phase(offset=-1)
    assert view.agent_index == 0
    run.cancel_all()
    assert all(control.cancel_requested for control in controls)

    projection.emit(
        event=SubagentProgressEvent(
            run_id="run", index=0, kind="done", iteration=2, text="final response"
        )
    )
    assert buffer.response_history[2] == "final response"
    projection.emit(
        event=SubagentRunFinished(
            run_id="run",
            results=(
                SubagentResult(task_index=0, response="archived", iterations=3),
                SubagentResult(task_index=1, response="other", iterations=1),
            ),
        )
    )
    assert run.running is False
    assert buffer.response_history[3] == "archived"
    assert buffer.status == "done"


def test_subagent_presentation_history_is_bounded_and_final_answer_is_complete() -> None:
    """Bound live history while keeping the complete final response"""
    projection = TelegramProjection()
    control = SimpleNamespace(request_cancel=lambda: True)
    projection.emit(event=SubagentRunStarted(run_id="run", tasks=(SubagentTask(prompt="inspect", role="scout"),), model_labels=("model",), controls=(control,), name="inspect", phased=False))

    for index in range(140):
        projection.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="chunk", text=f"{index}:" + "x" * 15000))
        projection.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="iteration", iteration=index + 1))
        call = ToolCall(command=f"read {index}", tool_name="read")
        projection.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="tool_started", call=call))
        projection.emit(event=SubagentProgressEvent(run_id="run", index=0, kind="tool_finished", call=call, result=ToolResult(name="read", status="ok", output="contents")))

    buffer = projection.subagent_runs["run"].buffers[0]
    assert list(buffer.response_history) == list(range(108, 140))
    assert all(len(text) <= 12000 for text in buffer.response_history.values())
    assert [event.command for event in buffer.tool_events] == [f"read {index}" for index in range(20, 140)]
    assert all(event.status == "done" for event in buffer.tool_events)
    final = "complete final response\n" * 4000
    projection.emit(event=SubagentRunFinished(run_id="run", results=(SubagentResult(task_index=0, response=final, iterations=140),)))
    assert len(buffer.response_history) == 32
    assert buffer.response_history[140] == final
    assert buffer.streaming_text == final


def test_completed_telegram_worker_reads_archived_details_without_live_payloads(tmp_path):
    """Keep complete Telegram final answers and logs on disk after completion"""
    service = create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    session = service.create()
    session.add_user_message(content="work")
    projection = TelegramProjection(archive_payload=session.archive_payload)
    control = SimpleNamespace(request_cancel=lambda: True)
    projection.emit(event=SubagentRunStarted(run_id="archived", tasks=(SubagentTask(prompt="inspect", role="scout"),), model_labels=("model",), controls=(control,)))
    final = "complete final response\n" * 4000
    projection.emit(event=SubagentRunFinished(run_id="archived", results=(SubagentResult(task_index=0, response=final, iterations=1),)))
    buffer = projection.subagent_runs["archived"].buffers[0]
    assert vars(buffer)["streaming_text"] == ""
    assert vars(buffer)["response_history"] == {}
    assert buffer.control is None
    assert buffer.streaming_text == final
    assert buffer.response_history == {1: final}
    assert vars(buffer)["streaming_text"] == ""


def test_round_progress_projection_supplies_status_working_state() -> None:
    """Verify round progress reaches Telegram status formatting"""
    projection = TelegramProjection()
    projection.emit(event=RoundProgressEvent(kind="start", model="sample", index=1, total=3))
    projection.emit(
        event=RoundProgressEvent(
            kind="usage", usage={"input_tokens": 20, "output_tokens": 7, "cache_read_tokens": 3}
        )
    )
    projection.emit(event=RoundProgressEvent(kind="calls", names=("shell",)))
    projection.emit(event=RoundProgressEvent(kind="call_started", call="shell"))
    projection.emit(event=RoundProgressEvent(kind="stream", text="working"))
    runtime = SimpleNamespace(
        session=SimpleNamespace(context_tokens=0, message_count=0, total_cost=0),
        model_label="sample",
        working_directory=Path("."),
        mode="agent",
    )

    runtime.agent_run = SimpleNamespace(
        model=SimpleNamespace(provider_id="provider", model_id="sample")
    )
    services = SimpleNamespace(
        runtime=runtime, providers=SimpleNamespace(get_provider=lambda *, provider_id: None)
    )
    text = format_status(
        services=services,
        bridge=SimpleNamespace(agent_busy=True),
        projection=projection,
        localization=SimpleNamespace(
            t=lambda *, key, **kwargs: key, format_duration=lambda seconds: str(seconds)
        ),
    )

    assert "shell" in text
    assert "tgm.st_tokens_in: 17" in text
    assert "tgm.st_tokens_out: 7" in text


def test_round_progress_does_not_follow_session_switches() -> None:
    """Keep completed round reports within their originating session"""
    runtime = SimpleNamespace(session=SimpleNamespace(id="old"))
    projection = TelegramProjection(current_session=lambda: runtime.session)
    projection.emit(event=RoundProgressEvent(kind="start"))
    projection.emit(event=RoundProgressEvent(kind="continue"))
    projection.emit(event=RoundProgressEvent(kind="finish"))
    assert projection.working.ai_requests == 2

    runtime.session = SimpleNamespace(id="new")
    projection.emit(event=RoundProgressEvent(kind="finish"))
    assert projection.working is None

    projection.emit(event=RoundProgressEvent(kind="continue"))
    assert projection.working.ai_requests == 1


@pytest.mark.parametrize(("answer", "allowed"), ((True, True), (False, False)))
def test_permission_broker_returns_approval_decision(answer, allowed) -> None:
    """Verify approval outcomes are returned as permission decisions"""
    request = PermissionRequest(
        risk=RiskAssessment(level="low"), operation="read", resources=("file",)
    )

    async def verify() -> None:
        """Resolve the request through the approval bridge"""
        decision = await TelegramPermissionBroker(
            bridge=SimpleNamespace(is_running=True, request_approval=AsyncMock(return_value=answer))
        ).decide(request=request)
        assert decision.allowed is allowed

    asyncio.run(verify())


def test_permission_broker_reports_unavailable_bridge_and_timeout() -> None:
    """Verify an unavailable approval does not grant permission"""
    request = PermissionRequest(risk=RiskAssessment(level="low"), operation="read")

    async def decide(transport) -> None:
        """Verify each unavailable approval state"""
        decision = await TelegramPermissionBroker(bridge=transport).decide(request=request)
        assert not decision.allowed
        assert decision.reason == "Telegram approval is unavailable"

    for transport in (
        SimpleNamespace(is_running=False),
        SimpleNamespace(is_running=True, request_approval=AsyncMock(return_value=None)),
    ):
        asyncio.run(decide(transport))


